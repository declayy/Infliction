import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { Window } from "happy-dom";

const here = path.dirname(fileURLToPath(import.meta.url));
const rendererDir = path.resolve(here, "../renderer");
const htmlSource = await readFile(path.join(rendererDir, "index.html"), "utf8");
const localModelsSource = await readFile(path.join(rendererDir, "local_models.js"), "utf8");
const appSource = await readFile(path.join(rendererDir, "app.js"), "utf8");
const appearanceSource = await readFile(path.join(rendererDir, "appearance.js"), "utf8").catch(() => "");
const contextMenuSource = await readFile(path.join(rendererDir, "context-menu.js"), "utf8").catch(() => "");
const cssSource = await readFile(path.join(rendererDir, "styles.css"), "utf8");
const uiV2CssSource = await readFile(path.join(rendererDir, "ui-v2.css"), "utf8");

function ok(payload) {
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    json: async () => payload,
    text: async () => typeof payload === "string" ? payload : JSON.stringify(payload),
  };
}

async function makeRenderer(
  url = "http://127.0.0.1:8377/", seededProviders = [], storedSettings = null,
  projectIndexError = false, extraSource = "", vaultLocked = false, modelList = [],
  llamaRuntimeStatus = { running: false },
  workerMemoryStatus = {
    system: {
      available: true, used_percent: 42.5, available_bytes: 2 * 1024 ** 3,
      peak_used_percent: 42.5, lowest_available_bytes: 2 * 1024 ** 3,
      level: "normal", warning_percent: 80, critical_percent: 92,
    },
    workers: [], active_workers: 0, finished_workers: 0,
  },
  productionDefault = false,
) {
  const window = new Window({ url });
  window.document.write(htmlSource.replace(/<script src="app\.js"><\/script>/, ""));

  const calls = [];
  const hosts = [];
  const folders = new Set();
  const files = new Set();
  const editorModels = [];
  const chatRequests = [];
  const selfReviewRequests = [];
  const browserRequests = [];
  const editorCalls = [];
  const fileContents = new Map();
  const projectStore = new Map();
  const historyClearGate = { promise: null };
  const workspaceGate = { promise: null };
  const fileGate = { promise: null, resolve: null };
  const chatStreamGate = { promise: null, resolve: null };
  const healthGate = { fail: false };
  const vaultGate = { ok: true, locked: vaultLocked };
  const elicitationGate = { request: null, decisions: [] };
  const approvalGate = { request: null, decisions: [] };
  let runtimeState = llamaRuntimeStatus;
  const providers = [...seededProviders];
  const environments = [{
    path: ".venv", interpreter: ".venv/Scripts/python.exe", config: "home = C:/Python",
  }];
  let workspace = "C:/infliction-qa";
  let activeProjectId = null;
  window.infliction = {
    openFolder: async () => "D:/infliction-qa",
    openExternal: async () => {},
  };
  window.fetch = async (url, options = {}) => {
    const parsed = new URL(url, window.location.href);
    hosts.push(parsed.origin);
    const method = (options.method || "GET").toUpperCase();
    let body = {};
    if (options.body) body = JSON.parse(options.body);
    calls.push({ path: parsed.pathname, query: Object.fromEntries(parsed.searchParams), method, body });

    if (parsed.pathname === "/api/vault/status") return ok({ locked: vaultGate.locked });
    if (parsed.pathname === "/api/vault/unlock" && method === "POST") {
      if (vaultGate.ok) vaultGate.locked = false;
      return ok({ ok: vaultGate.ok });
    }
    if (parsed.pathname === "/api/health") {
      if (healthGate.fail) {
        return { ok: false, status: 503, statusText: "Unavailable", json: async () => ({}) };
      }
      return ok({ workspace });
    }
    if (parsed.pathname === "/api/ollama/status") return ok({
      available: false,
      url: "http://127.0.0.1:11434",
      error: "Server nicht gestartet oder nicht erreichbar unter http://127.0.0.1:11434.",
    });
    if (parsed.pathname === "/api/llama-cpp/status") return ok(runtimeState);
    if (parsed.pathname === "/api/llama-cpp/start" && method === "POST") {
      runtimeState = {running:true, healthy:true, model_id:body.model_path.split(/[\\/]/).at(-1).replace(/\.gguf$/i, "")};
      return ok(runtimeState);
    }
    if (parsed.pathname === "/api/models") return ok({ models: modelList });
    if (parsed.pathname === "/api/knowledge/search") {
      return ok({ result: "REA Triage: read-only, 161 Eintraege" });
    }
    if (parsed.pathname === "/api/knowledge/coding-search") {
      return ok({ result: "JavaScript Promise und AbortController" });
    }
    if (parsed.pathname === "/api/knowledge/playbooks") {
      return ok({ playbooks: ["rea-triage", "capability-gates", "agent-catalog"] });
    }
    if (parsed.pathname === "/api/knowledge/playbook") {
      return ok({ content: `REA Read-only Triage · ${parsed.searchParams.get("name")}` });
    }
    if (parsed.pathname === "/api/lab/control" && method === "POST") {
      return ok({ result: body.action === "open"
        ? JSON.stringify({ token: "lab-test-token", pid: body.pid, allow_write: body.allow_write })
        : JSON.stringify({ action: body.action, success: true }) });
    }
    if (parsed.pathname === "/api/lab/events") {
      return ok({ events: [{ seq: 1, event: "lab_mutation", kind: "write" }] });
    }
    if (parsed.pathname === "/api/lab/approval/next") {
      const request = approvalGate.request;
      approvalGate.request = null;
      return ok({ request });
    }
    if (parsed.pathname === "/api/lab/approval/decision" && method === "POST") {
      approvalGate.decisions.push(body);
      return ok({ ok: true });
    }
    if (parsed.pathname === "/api/mcp/elicitation/next") {
      const request = elicitationGate.request;
      elicitationGate.request = null;
      return ok({ request });
    }
    if (parsed.pathname === "/api/mcp/elicitation/decision" && method === "POST") {
      elicitationGate.decisions.push(body);
      return ok({ ok: true });
    }
    if (parsed.pathname === "/api/drives") {
      return ok([{ letter: "C", path: "C:/" }, { letter: "D", path: "D:/" }]);
    }
    if (parsed.pathname === "/api/environments" && method === "GET") {
      return ok({ environments, count: environments.length, scan_complete: true,
        active: environments.find((item) => item.active)?.path || "" });
    }
    if (parsed.pathname === "/api/environments" && method === "POST") {
      if (body.action === "venv_create") {
        environments.push({ path: body.path, interpreter: `${body.path}/Scripts/python.exe` });
        return ok({ ok: true, created: body.path });
      }
      if (body.action === "venv_inspect") {
        const environment = environments.find((item) => item.path === body.path);
        return environment
          ? ok({ ...environment, config: "home = C:/Python" })
          : { ok: false, status: 400, statusText: "Not found", json: async () => ({ detail: "Not found" }) };
      }
      if (body.action === "venv_activate") {
        environments.forEach((item) => { item.active = item.path === body.path; });
        return ok({ ok: true, active: body.path });
      }
      if (body.action === "venv_deactivate") {
        environments.forEach((item) => { item.active = false; });
        return ok({ ok: true, active: "" });
      }
      if (body.action === "venv_remove") {
        const index = environments.findIndex((item) => item.path === body.path);
        if (index >= 0) environments.splice(index, 1);
        return ok({ ok: true });
      }
    }
    if (parsed.pathname === "/api/providers" && method === "GET") return ok({ providers: providers.map(({ api_key, ...provider }) => provider) });
    if (parsed.pathname === "/api/providers" && method === "POST") {
      const saved = {
        ...body,
        uncensored: body.id === "openrouter"
          && body.base_url === "https://openrouter.ai/api/v1"
          && body.model === "cognitivecomputations/dolphin-mistral-24b-venice-edition:free",
      };
      const index = providers.findIndex((provider) => provider.id === body.id);
      if (index < 0) providers.push(saved);
      else providers[index] = saved;
      return ok({ ok: true });
    }
    const providerModels = parsed.pathname.match(/^\/api\/providers\/([^/]+)\/models$/);
    if (providerModels && method === "GET") {
      return ok({ models: [
        { id: "openrouter/free", name: "Free router" },
        { id: "paid/model", name: "Paid model" },
        { id: "vendor/model:free", name: "Free model" },
        { id: "cognitivecomputations/dolphin-mistral-24b-venice-edition:free", name: "Venice Uncensored" },
      ] });
    }
    const providerEnabled = parsed.pathname.match(/^\/api\/providers\/([^/]+)\/enabled$/);
    if (providerEnabled && method === "POST") {
      if (providerEnabled[1] === "failing" && body.enabled) {
        return { ok: false, status: 500, statusText: "Server Error", json: async () => ({}) };
      }
      const provider = providers.find((item) => item.id === providerEnabled[1]);
      if (provider) provider.enabled = body.enabled;
      return ok({ ok: true });
    }
    const providerDelete = parsed.pathname.match(/^\/api\/providers\/([^/]+)$/);
    if (providerDelete && method === "DELETE") {
      const index = providers.findIndex((provider) => provider.id === providerDelete[1]);
      if (index >= 0) providers.splice(index, 1);
      return ok({ ok: true });
    }
    if (parsed.pathname === "/api/projects" && method === "GET") {
      if (projectIndexError) return ok({ error: "corrupt", locked: false, projects: [] });
      return ok({ locked: false, active: activeProjectId,
        projects: [...projectStore.values()].map((project) => ({
          id: project.id, name: project.name, workspace: project.workspace,
          workspace_exists: project.workspace_exists !== false,
          message_count: 0, updated: 1,
        })) });
    }
    if (parsed.pathname === "/api/projects" && method === "POST") {
      const id = projectStore.size === 0 ? "qa-project" : `qa-project-${projectStore.size + 1}`;
      const project = { id, name: body.name, workspace: body.workspace, messages: [] };
      projectStore.set(id, project);
      activeProjectId = id;
      workspace = body.workspace;
      return ok({ project, workspace, tree: [] });
    }
    const projectMessages = parsed.pathname.match(/^\/api\/projects\/([^/]+)\/messages$/);
    if (projectMessages && method === "POST") {
      const project = projectStore.get(projectMessages[1]);
      if (!project) return { ok: false, status: 404, statusText: "Not found", json: async () => ({}) };
      project.messages = body;
      if (historyClearGate.promise) await historyClearGate.promise;
      return ok({ ok: true });
    }
    const projectRunEvents = parsed.pathname.match(/^\/api\/projects\/([^/]+)\/run-events$/);
    if (projectRunEvents && method === "DELETE") {
      if (!projectStore.has(projectRunEvents[1])) {
        return { ok: false, status: 404, statusText: "Not found", json: async () => ({}) };
      }
      return ok({ ok: true });
    }
    const projectRename = parsed.pathname.match(/^\/api\/projects\/([^/]+)\/rename$/);
    if (projectRename && method === "POST") {
      const project = projectStore.get(projectRename[1]);
      if (!project) return { ok: false, status: 404, statusText: "Not found", json: async () => ({}) };
      project.name = body.name;
      return ok({ ok: true });
    }
    const projectDelete = parsed.pathname.match(/^\/api\/projects\/([^/]+)$/);
    if (projectDelete && method === "DELETE") {
      projectStore.delete(projectDelete[1]);
      if (activeProjectId === projectDelete[1]) {
        // Wie der Server: das verbleibende Projekt wird automatisch aktiv.
        activeProjectId = [...projectStore.values()][0]?.id || null;
        const remaining = activeProjectId && projectStore.get(activeProjectId);
        if (remaining) workspace = remaining.workspace;
      }
      return ok({ ok: true, projects: [...projectStore.values()], active: activeProjectId });
    }
    const activation = parsed.pathname.match(/^\/api\/projects\/([^/]+)\/activate$/);
    if (activation && method === "POST") {
      const project = projectStore.get(activation[1]);
      if (!project) return { ok: false, status: 404, statusText: "Not found", json: async () => ({}) };
      activeProjectId = project.id;
      workspace = project.workspace;
      return ok({ ok: true, project, messages: project.messages, workspace, tree: [] });
    }
    const projectWorkspace = parsed.pathname.match(/^\/api\/projects\/([^/]+)\/workspace$/);
    if (projectWorkspace && method === "POST") {
      const project = projectStore.get(projectWorkspace[1]);
      if (!project) return { ok: false, status: 404, statusText: "Not found", json: async () => ({}) };
      project.workspace = body.workspace;
      project.workspace_exists = true;
      workspace = project.workspace;
      return ok({ ok: true, workspace, tree: [] });
    }
    const projectKnowledgeList = parsed.pathname.match(/^\/api\/projects\/([^/]+)\/knowledge\/list$/);
    if (projectKnowledgeList && method === "GET") {
      return ok({ ok: true, entries: projectStore.get(projectKnowledgeList[1])?.knowledge || [] });
    }
    const projectKnowledge = parsed.pathname.match(/^\/api\/projects\/([^/]+)\/knowledge$/);
    if (projectKnowledge && method === "GET") {
      const q = (parsed.searchParams.get("q") || "").toLowerCase();
      const entries = (projectStore.get(projectKnowledge[1])?.knowledge || [])
        .filter((entry) => `${entry.title} ${entry.content}`.toLowerCase().includes(q));
      return ok({ ok: true, query: q, entries });
    }
    if (projectKnowledge && method === "POST") {
      const project = projectStore.get(projectKnowledge[1]);
      if (!project) return { ok: false, status: 404, statusText: "Not found", json: async () => ({}) };
      const entry = {
        title: body.title || body.url || "Ohne Titel",
        url: body.url || `notiz://${project.id}/1`,
        source: body.source || "manuell",
        content: body.content,
        updated: 1,
      };
      project.knowledge = [entry, ...(project.knowledge || [])];
      return ok({ ok: true, entries: project.knowledge });
    }
    if (parsed.pathname === "/api/tree") {
      return ok([
        ...[...folders].map((name) => ({
          name: name.split("/").at(-1), path: name, type: "dir", children: [],
        })),
        ...[...files].map((name) => ({
          name: name.split("/").at(-1), path: name, type: "file",
        })),
      ]);
    }
    if (parsed.pathname === "/api/tree/all") {
      return ok([
        ...[...files].map((name) => ({
          name: name.split("/").at(-1), path: name, type: "file",
        })),
        // Liegt nicht im lazy geladenen Explorer-Baum und muss trotzdem
        // ueber Quick Open auffindbar sein.
        { name: "hidden.md", path: "docs/deep/hidden.md", type: "file" },
      ]);
    }
    if (parsed.pathname === "/api/create" && method === "POST") {
      (body.type === "dir" ? folders : files).add(body.path);
      return ok({ path: body.path, type: body.type });
    }
    if (parsed.pathname === "/api/rename" && method === "POST") {
      const isFolder = folders.has(body.src);
      const movePaths = (set) => {
        for (const current of [...set]) {
          if (current !== body.src && !current.startsWith(body.src + "/")) continue;
          set.delete(current);
          set.add(body.dst + current.slice(body.src.length));
        }
      };
      movePaths(folders);
      movePaths(files);
      for (const current of [...fileContents.keys()]) {
        if (current !== body.src && !current.startsWith(body.src + "/")) continue;
        const content = fileContents.get(current);
        fileContents.delete(current);
        fileContents.set(body.dst + current.slice(body.src.length), content);
      }
      if (!isFolder && !folders.has(body.dst) && !files.has(body.dst)) files.add(body.dst);
      return ok({ ok: true, path: body.dst });
    }
    if (parsed.pathname === "/api/delete" && method === "POST") {
      folders.delete(body.path);
      files.delete(body.path);
      return ok({ ok: true, checkpoint_id: "0123456789abcdef" });
    }
    if (parsed.pathname === "/api/file" && method === "GET") {
      if (fileGate.promise) await fileGate.promise;
      const filePath = parsed.searchParams.get("path");
      return ok({
        path: filePath,
        content: fileContents.has(filePath) ? fileContents.get(filePath) : "print('qa')\n",
      });
    }
    if (parsed.pathname === "/api/file" && method === "POST") return ok({ ok: true });
    if (parsed.pathname === "/api/grep") return ok("src/app.py:2: match found");
    if (parsed.pathname === "/api/browser/control" && method === "POST") {
      browserRequests.push(body);
      return ok({
        ok: true,
        result: `Titel: QA ${body.action}${body.url ? " · " + body.url : ""} <b>unsafe</b>`,
      });
    }
    if (parsed.pathname === "/api/self-review" && method === "POST") {
      selfReviewRequests.push(body);
      if (body.files.includes("broken.py")) {
        return ok({ ok: false, files: [], findings: [], rejected: [], counts: {} });
      }
      if (body.files.includes("xsserr.py")) {
        return {
          ok: false,
          status: 500,
          statusText: "Server Error",
          json: async () => ({ detail: '<img src=x onerror="alert(1)"> Modelltfehler' }),
        };
      }
      if (body.files.includes("boom.py")) {
        return {
          ok: false,
          status: 500,
          statusText: "Server Error",
          json: async () => ({ detail: "Modell nicht erreichbar" }),
        };
      }
      const clean = body.files.includes("clean.py") || body.files.includes("second.py");
      const findings = clean ? [] : [{
        file: "src/app.py",
        line: 3,
        claim: 'eval(user) <img src=x onerror="alert(1)">',
        fix: "Eval durch Parser ersetzen",
        category: "defense",
        evidence: "eval(user)",
        verified_at: "src/app.py:3",
      }];
      return ok({
        ok: true,
        files: body.files,
        findings,
        rejected: [{ file: "src/app.py", reason: "Belegstelle fehlt" }],
        counts: { files: body.files.length, findings: findings.length, rejected: 1 },
      });
    }
    if (parsed.pathname === "/api/chat" && method === "POST") {
      chatRequests.push(body);
      if (body.message === "Structured tool failure") {
        const events = [
          { type: "tool_start", id: "tool-error", name: "mcp__rea__list_procedures", args: "{}" },
          { type: "tool_result", id: "tool-error", name: "mcp__rea__list_procedures",
            ok: false, ms: 12, preview: "No app is open", error: {
              code: "TARGET_UNAVAILABLE", cause: "No app is open",
              retryable: false, retryability: "not_retryable",
              diagnostics: { operation: "list_procedures" },
            } },
          { type: "final", text: "Tool unavailable", tool_rounds: 1,
            reflections: 0, gaps: 1, tools_used: ["mcp__rea__list_procedures"] },
        ];
        const bytes = new TextEncoder().encode(events.map((event) => JSON.stringify(event) + "\n").join(""));
        let sent = false;
        return {
          ok: true, status: 200,
          body: { getReader: () => ({
            read: async () => sent
              ? { done: true }
              : (sent = true, { done: false, value: bytes }),
          }) },
        };
      }
      if (body.message === "Deferred UI action") {
        const encode = (event) => new TextEncoder().encode(JSON.stringify(event) + "\n");
        const uiAction = {
          type: "ui_action", action: "project_switch",
          args: { project_id: [...projectStore.keys()][0] },
        };
        const finalEvent = {
          type: "final", text: "Stream fertig", tool_rounds: 0,
          reflections: 0, gaps: 0, tools_used: [],
        };
        let stage = 0;
        return {
          ok: true,
          status: 200,
          body: { getReader: () => ({
            read: async () => {
              if (stage === 0) {
                stage = 1;
                return { done: false, value: encode(uiAction) };
              }
              if (chatStreamGate.promise) await chatStreamGate.promise;
              if (stage === 1) {
                stage = 2;
                return { done: false, value: encode(finalEvent) };
              }
              return { done: true };
            },
          }) },
        };
      }
      if (body.message === "Project no longer exists") {
        return {
          ok: false,
          status: 404,
          statusText: "Not Found",
          json: async () => ({ detail: "Projekt nicht gefunden; bitte Projekt neu laden." }),
        };
      }
      if (body.message === "XSS tool name") {
        const events = [
          { type: "final", text: "done", tool_rounds: 1, reflections: 1, gaps: 1,
            tools_used: ['"><img src=x onerror=alert(1)>'] },
          { type: "saved", project: "qa-project", count: "<script>alert(2)</script>" },
        ];
        const bytes = new TextEncoder().encode(events.map((event) => JSON.stringify(event) + "\n").join(""));
        let sent = false;
        return {
          ok: true,
          status: 200,
          body: { getReader: () => ({
            read: async () => sent
              ? { done: true }
              : (sent = true, { done: false, value: bytes }),
          }) },
        };
      }
      if (body.message === "Malformed NDJSON") {
        // Kaputte Zeile + letzter Datensatz ohne abschliessendes Newline.
        const bytes = new TextEncoder().encode(
          `nicht-json\n${JSON.stringify({ type: "content", text: "Letzter Satz" })}`,
        );
        let sent = false;
        return {
          ok: true,
          status: 200,
          body: { getReader: () => ({
            read: async () => sent
              ? { done: true }
              : (sent = true, { done: false, value: bytes }),
          }) },
        };
      }
      if (body.message === "Fail after partial output") {
        const events = [
          { type: "content", text: "Partial output" },
          { type: "error", message: "Provider connection dropped" },
        ];
        const bytes = new TextEncoder().encode(events.map((event) => JSON.stringify(event) + "\n").join(""));
        let sent = false;
        return {
          ok: true,
          status: 200,
          body: { getReader: () => ({
            read: async () => sent
              ? { done: true }
              : (sent = true, { done: false, value: bytes }),
          }) },
        };
      }
      if (body.message === "Abort after partial output") {
        const partial = new TextEncoder().encode(JSON.stringify({ type: "content", text: "Partial answer" }) + "\n");
        let reads = 0;
        return {
          ok: true,
          status: 200,
          body: { getReader: () => ({
            read: async () => {
              const readIndex = reads++;
              if (readIndex === 0) return { done: false, value: partial };
              if (readIndex > 1) return { done: true };
              if (chatStreamGate.promise) await chatStreamGate.promise;
              const stopped = new TextEncoder().encode(JSON.stringify({
                type: "final", text: "[Antwort abgebrochen]\nPartial answer",
                cancelled: true, gaps: 1,
              }) + "\n");
              return { done: false, value: stopped };
            },
          }) },
        };
      }
      const events = body.message === "Correct stale streamed answer"
        ? [
          { type: "content", text: "Wrong report about another file." },
          { type: "provider_reset" },
          { type: "content", text: "More unsupported claims." },
          { type: "final", text: "Verified summary for the selected file.", replace_streamed: true },
        ]
        : [
          { type: "content", text: "discard this partial" },
          { type: "thinking", text: "stale reasoning" },
          { type: "reflection", text: "stale reflection" },
          { type: "provider_fallback", text: "Switch provider" },
          { type: "provider_reset", reason: "provider_retry" },
          { type: "content", text: 'web_search(query="wrongly displayed")' },
          { type: "provider_reset", reason: "textual_tool_recovery" },
          { type: "content", text: "Final " },
          { type: "content", text: "answer" },
          { type: "reflection", text: "check " },
          { type: "reflection", text: "done" },
          { type: "model_metrics", model: "local-model", elapsed_ms: 4200, load_duration_ms: 300, first_event_ms: 900, prompt_eval_count: 1200, prompt_cached_tokens: 88, prompt_eval_duration_ms: 310, prompt_tokens_per_second: 3870.97, context_budget: 8192, eval_count: 80, eval_duration_ms: 2200, generation_tokens_per_second: 36.36, tokens_per_second: 20, model_size_bytes: 10_737_418_240, vram_size_bytes: 8_589_934_592, process_memory_bytes: 6_442_450_944, process_vram_bytes: 4_294_967_296, peak_process_memory_bytes: 8_589_934_592, peak_process_vram_bytes: 6_442_450_944, kv_cache_bytes: 67_108_864, kv_cache_logical_bytes: 64_000_000, peak_kv_cache_bytes: 134_217_728, outcome: "complete" },
          { type: "final", text: "Final answer", reflections: 1 },
          { type: "saved", project: body.project_id, count: 2 },
        ];
      const bytes = new TextEncoder().encode(events.map((event) => JSON.stringify(event) + "\n").join(""));
      let sent = false;
      return {
        ok: true,
        status: 200,
        body: { getReader: () => ({
          read: async () => sent
            ? { done: true }
            : (sent = true, { done: false, value: bytes }),
        }) },
      };
    }
    if (parsed.pathname === "/api/workspace" && method === "POST") {
      workspace = body.path;
      if (activeProjectId && projectStore.has(activeProjectId)) {
        projectStore.get(activeProjectId).workspace = workspace;
      }
      if (workspaceGate.promise) await workspaceGate.promise;
      return ok({ workspace });
    }
    if (parsed.pathname === "/api/dir") return ok([]);
    if (parsed.pathname === "/api/agents/status") return ok({
      roles: [{ name: "explore", description: "Nur lesen", read_only: true, tools: ["read_file"] }],
      history: [{
        role: "explore", task: "Pruefe app.js", summary: "Alles ok", tools_used: ["read_file"],
        mutated: false, events: 3, finished_at: 1_700_000_000,
      }],
    });
    if (parsed.pathname === "/api/checkpoints") {
      if (body.action === "list") return ok({ ok: true, checkpoints: [{
        id: "cp123", path: "src/app.py", tool: "write_file",
        sha256: "abcdef1234567890", created_at: 1_700_000_000,
        kind: "file", size: 123,
      }] });
      if (body.action === "snapshot") return ok({ ok: true, checkpoint: { id: "cp124" } });
      if (body.action === "verify") return ok({
        ok: true,
        result: `Checkpoint ${body.checkpoint_id}: Backup-Prüfsumme gültig; isolierter Rewind und Readback bestanden. Originalziel unverändert.`,
      });
      return ok({ ok: true, result: `Rewind ${body.checkpoint_id}` });
    }
    if (parsed.pathname === "/api/memory") {
      if (body.action === "read") return ok({
        ok: true, result: "# Infliction Projektgedächtnis\n- Merke X\n__infliction_ui__{\"action\":\"show_memory\"}",
      });
      return ok({ ok: true, result: "Gedächtnis gespeichert." });
    }
    if (parsed.pathname === "/api/chat/steer" || parsed.pathname === "/api/chat/cancel") {
      if (parsed.pathname === "/api/chat/cancel") chatStreamGate.resolve?.();
      return ok({ ok: true, cancelled: true, queued: 1 });
    }
    if (parsed.pathname === "/api/commands") return ok({
      ok: true,
      commands: [
        { name: "review", description: "Code pruefen", source: "builtin" },
        { name: "test", description: "Tests ausfuehren", source: "builtin" },
      ],
      skills: [{ name: "rea-triage", description: "Read-only Triage" }],
    });
    if (parsed.pathname === "/api/tools") return ok({
      count: 2,
      tools: [
        { name: "runtime_analyze", group: "analyse", description: "Read-only Prozessanalyse", read_only: true, mutating: false },
        { name: "write_file", group: "datei", description: "Datei schreiben", read_only: false, mutating: true },
      ],
    });
    if (parsed.pathname === "/api/mcp/status") return ok({
      servers: { forum: {
        transport: "http", approval: "prompt", read_only: true, error: "",
        provider_name: "forum-server", provider_version: "1.2.0",
        tool_manifest_sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
        trust_state: "pin_match",
        discovery_warnings: ["mcp__forum__broken: invalid input schema <img src=x onerror=alert(1)>"],
      } },
      approved: [], tool_count: 2,
    });
    if (parsed.pathname === "/api/mcp/events") return ok({
      events: [{ seq: 1, stream_id: "test-stream", time: 1_700_000_000,
        server: "forum", method: "notifications/message", level: "warning",
        progress: null, total: null, message: "<img src=x onerror=alert(1)>" }],
      latest_seq: 1, stream_id: "test-stream", gap: false,
    });
    if (parsed.pathname === "/api/mcp/approve") return ok({ ok: true, approved: body.tool });
    if (parsed.pathname === "/api/plan/status") return ok({
      active: false, status: "planning", task: "Refactor", plan: "Schritt 1\nSchritt 2",
      updated_at: 1_700_000_000, plan_path: ".infliction/plan.md",
    });
    if (parsed.pathname.startsWith("/api/plan/") && method === "POST") {
      return ok({ ok: true, status: body.action || "ok" });
    }
    if (parsed.pathname === "/api/platform/state") return ok({
      tasks: { t1: { title: "Plattform-Task" } },
      schedule: {}, plugins: {}, profiles: {}, workflows: {},
      cost: [{ amount: 1 }], state_dir: ".infliction",
    });
    if (parsed.pathname === "/api/worker-memory/status") return ok(workerMemoryStatus);
    throw new Error(`Unexpected renderer API request: ${method} ${parsed.pathname}`);
  };
  window.TextDecoder = TextDecoder;
  if (storedSettings) window.localStorage.setItem("infliction.settings", JSON.stringify(storedSettings));

  const testedApp = productionDefault ? appSource : appSource.replace(/const DEFAULT_MODEL = "[^"]+";/, 'const DEFAULT_MODEL = "qwythos-v2-mtp-q6k:latest";');
  window.eval(contextMenuSource + "\n" + appearanceSource + "\n" + localModelsSource + "\n" + testedApp + (extraSource ? "\n" + extraSource : ""));
  // happy-dom raeumt Timer beim close() nicht auf: Streams hier explizit stoppen.
  const nativeClose = window.close.bind(window);
  window.close = () => {
    try {
      window.eval("stopAtmosphere(); stopLabEvents(); stopReaEvents(); stopFsEvents(); if (labApprovalTimer) clearInterval(labApprovalTimer); labApprovalTimer = null; if (workerMemoryTimer) clearInterval(workerMemoryTimer); workerMemoryTimer = null; if (llamaStatusTimer) clearInterval(llamaStatusTimer); llamaStatusTimer = null; if (traceHideTimer) clearTimeout(traceHideTimer);");
    } catch (_) {}
    void window.happyDOM.abort();
    nativeClose();
  };
  window.monaco = {
    Uri: { parse: (value) => ({ toString: () => value }) },
    editor: {
      defineTheme: (name, definition) => window.__monacoThemeCalls.push({ name, definition }),
      setTheme: (name) => window.__monacoThemeCalls.push({ selected: name }),
      getModels: () => editorModels,
      createModel: (value, _language, uri) => {
        let current = value;
        let disposed = false;
        const model = {
          uri,
          getValue: () => current,
          setValue: (next) => { current = next; model.onChange?.(); },
          onDidChangeContent: (callback) => { model.onChange = callback; },
          isDisposed: () => disposed,
          dispose: () => {
            disposed = true;
            const index = editorModels.indexOf(model);
            if (index >= 0) editorModels.splice(index, 1);
          },
        };
        editorModels.push(model);
        return model;
      },
      create: () => ({
        setModel: () => {},
        restoreViewState: () => {},
        focus: () => {},
        onDidChangeCursorPosition: () => {},
        revealLineInCenter: (line) => editorCalls.push({ type: "reveal", line }),
        setPosition: (position) => editorCalls.push({ type: "position", position }),
      }),
    },
  };
  window.__monacoThemeCalls = [];
  window.eval("loadMonaco = async () => window.monaco");
  await waitFor(() => window.document.querySelector("#sbMsg")?.textContent.startsWith("Projekt angelegt:")
    || window.document.querySelector("#sbMsg")?.textContent === "Infliction bereit"
    || (window.document.querySelector("#sbMsg")?.textContent || "").includes("Backend nicht erreichbar")
    || (window.document.querySelector("#sbMsg")?.textContent || "").includes("Projektindex beschädigt")
    || (window.document.querySelector("#sbMsg")?.textContent || "").includes("Vault gesperrt"));
  return { window, calls, hosts, folders, files, chatRequests, selfReviewRequests, browserRequests, editorCalls, fileContents, projectStore, historyClearGate, workspaceGate, fileGate, chatStreamGate, healthGate, vaultGate, providers, elicitationGate, approvalGate };
}

async function waitFor(predicate, timeoutMs = 1000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
  assert.ok(predicate(), "renderer state did not settle before timeout");
}

test("dependency installation approval opens a reviewed dialog and posts the explicit choice", async (t) => {
  const { window, approvalGate } = await makeRenderer(
    "http://127.0.0.1:8377/", [], null, false,
    "window.__approvalTest = { poll: pollLabApproval, busy: () => labApprovalBusy };",
  );
  t.after(() => window.close());
  approvalGate.request = {
    id: "dependency-approval-1", pid: 0, process_name: "npm Dependency-Installation",
    capabilities: ["dependency_install"],
    resource: "Projekt: C:/work\nManifest: package.json\nLockfile: package-lock.json\nQuellen: https://registry.example.test\nBefehl: npm ci\nGeänderte Ziele: node_modules/",
  };
  await waitFor(() => !window.__approvalTest.busy());
  void window.__approvalTest.poll();
  await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden"));
  assert.equal(window.document.querySelector("#dialogTitle").textContent, "Paketinstallation freigeben?");
  assert.match(window.document.querySelector("#dialogMessage").textContent, /Manifest, Lockfile, Befehl, Quellen und Schreibziele/);
  assert.match(window.document.querySelector("#dialogMessage").textContent, /registry\.example\.test/);
  assert.equal(window.document.querySelector("#dialogConfirm").textContent, "Installation erlauben");
  window.document.querySelector("#dialogConfirm").click();
  await waitFor(() => approvalGate.decisions.length === 1);
  assert.deepEqual(approvalGate.decisions[0], { id: "dependency-approval-1", approved: true });
});

test("context menu keeps keyboard focus, clamps to the window and restores its invoker", async (t) => {
  const window = new Window({ url: "http://127.0.0.1:8377/" });
  window.document.write('<button id="invoker">Target</button>');
  window.eval(contextMenuSource);
  const menu = window.InflictionContextMenu.create({ document: window.document, window });
  const invoker = window.document.querySelector("#invoker");
  invoker.focus();
  const invoked = [];
  menu.open({
    label: "Dateiaktionen",
    invoker,
    x: 10000,
    y: 10000,
    items: [
      { label: "Open", run: () => invoked.push("open") },
      { label: "Disabled", disabled: true, run: () => invoked.push("disabled") },
      { label: "Delete", danger: true, run: () => invoked.push("delete") },
    ],
  });
  const host = window.document.querySelector("#appContextMenu");
  assert.equal(host.getAttribute("role"), "menu");
  assert.equal(host.getAttribute("aria-label"), "Dateiaktionen");
  assert.equal(window.document.activeElement.textContent, "Open");
  const items = [...host.querySelectorAll('[role="menuitem"]')];
  assert.equal(items[1].disabled, true);
  items[0].dispatchEvent(new window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
  assert.equal(window.document.activeElement.textContent, "Delete");
  window.document.activeElement.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  assert.deepEqual(invoked, ["delete"]);
  assert.equal(host.classList.contains("hidden"), true);
  assert.equal(window.document.activeElement, invoker);
  menu.open({ label: "Aktionen", invoker, x: 10, y: 12, items: [{ label: "Close", run() {} }] });
  window.document.querySelector("#appContextMenu [role=menuitem]").dispatchEvent(
    new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
  );
  assert.equal(menu.isOpen(), false);
  assert.equal(window.document.activeElement, invoker);
  t.after(() => window.close());
});

test("activity navigation groups every panel and pins Settings separately", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const expected = {
    workspace: ["explorer", "search", "git", "inspect"],
    agent: ["companion", "agents", "memory", "plan", "knowledge", "browser"],
    review: ["selfreview", "checkpoints", "debug"],
    tools: ["tools", "mcp", "lab", "platform"],
  };
  for (const [group, panels] of Object.entries(expected)) {
    const buttons = [...window.document.querySelectorAll(`[data-panel-group="${group}"] .act`)];
    assert.deepEqual(buttons.map((button) => button.dataset.panel), panels);
  }
  assert.equal(window.document.querySelectorAll("#activity [data-panel=settings]").length, 1);
  window.document.querySelector('[data-activity-group="tools"]').click();
  assert.equal(window.document.querySelector('[data-activity-group="tools"]').getAttribute("aria-pressed"), "true");
  assert.equal(window.document.querySelector('[data-panel-group="tools"]').hidden, false);
  assert.equal(window.document.querySelector('[data-panel-group="workspace"]').hidden, true);
  assert.equal(JSON.parse(window.localStorage.getItem("infliction.settings")).activityGroup, "tools");
  assert.equal(window.document.querySelectorAll('#activity .act:not([data-panel="settings"])').length, 17);
});

test("v2 activity rail stays viewport-bound so Settings remains reachable", () => {
  assert.match(uiV2CssSource, /#shell\s*\{[^}]*grid-template-rows:\s*minmax\(0,\s*1fr\)/s);
  assert.match(uiV2CssSource, /#activity\s*\{[^}]*height:\s*100%/s);
  assert.match(uiV2CssSource, /#activity\s*>\s*\[data-panel="settings"\]\s*\{[^}]*margin-top:\s*auto/s);
});

test("Design Studio closes back to the previous workspace and styles its close control", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="settings"]').click();
  assert.equal(window.document.querySelector("#designPanel").hidden, false);
  assert.equal(window.document.body.classList.contains("design-studio-open"), true);
  window.document.querySelector("#designPanelClose").click();
  assert.equal(window.document.querySelector("#designPanel").hidden, true);
  assert.equal(window.document.body.classList.contains("design-studio-open"), false);
  assert.match(uiV2CssSource, /#designPanelClose\s*\{[^}]*appearance:\s*none/s);
  assert.match(htmlSource, /id="designPanelClose"[^>]*>\s*<svg/s);
  for (const preset of ["gothic", "blood", "glacier", "monochrome", "violet", "sepia"]) {
    assert.match(htmlSource, new RegExp(`studio-preset[^>]*data-appearance-preset="${preset}"[\\s\\S]*?preset-copy`));
    assert.match(uiV2CssSource, new RegExp(`studio-preset\\[data-appearance-preset="${preset}"\\]::before`));
  }
  assert.equal((htmlSource.match(/class="studio-preset(?: active)?"/g) || []).length, 6);
});

test("appearance presets apply distinct complete looks", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-appearance-preset="blood"]').click();
  const appearance = JSON.parse(window.localStorage.getItem("infliction.settings")).appearance;
  assert.equal(appearance.preset, "blood");
  assert.equal(appearance.surfaces.chat, 94);
  assert.equal(appearance.effects.grain, true);
  assert.equal(appearance.effects.aurora, false);
  assert.equal(appearance.edgeFinish, "Glow edge");
});

test("Design Studio tabs show one coherent settings group at a time", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-design-scroll="paletteSection"]').click();
  assert.equal(window.document.querySelector("#brandSection").hidden, true);
  assert.equal(window.document.querySelector("#paletteSection").hidden, false);
  assert.equal(window.document.querySelector('[data-design-scroll="paletteSection"]').getAttribute("aria-pressed"), "true");
  window.document.querySelector('[data-design-scroll="effectsSection"]').click();
  assert.equal(window.document.querySelector("#paletteSection").hidden, true);
  assert.equal(window.document.querySelector("#effectsSection").hidden, false);
});

test("programmatic panel navigation reveals the owning activity group", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  await window.eval("selfReviewOpenPanel()");
  assert.equal(window.document.querySelector('[data-activity-group="review"]').getAttribute("aria-pressed"), "true");
  assert.equal(window.document.querySelector('[data-panel-group="review"]').hidden, false);
  assert.equal(window.document.querySelector("#panel-selfreview").classList.contains("active"), true);
});

test("activity group and selected panel restore after renderer startup", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], {
    activityGroup: "tools", activePanel: "lab",
  });
  t.after(() => window.close());
  assert.equal(window.document.querySelector('[data-activity-group="tools"]').getAttribute("aria-pressed"), "true");
  assert.equal(window.document.querySelector('[data-panel-group="tools"]').hidden, false);
  assert.equal(window.document.querySelector('[data-panel="lab"]').classList.contains("active"), true);
  assert.equal(window.document.querySelector("#panel-lab").classList.contains("active"), true);
});

test("Explorer right click opens actions without opening the file", async (t) => {
  const { window, calls, files } = await makeRenderer();
  t.after(() => window.close());
  files.add("src/main.py");
  await window.eval("refreshTree()");
  const file = window.document.querySelector('.node[data-path="src/main.py"]');
  file.dispatchEvent(new window.MouseEvent("contextmenu", {
    bubbles: true, cancelable: true, clientX: 40, clientY: 50,
  }));
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(calls.some((call) => call.path === "/api/file" && call.method === "GET"), false);
  const menu = window.document.querySelector("#appContextMenu");
  assert.equal(menu.classList.contains("hidden"), false);
  assert.deepEqual([...menu.querySelectorAll('[role="menuitem"]')].map((item) => item.textContent), [
    "Öffnen", "Neue Datei", "Neuer Ordner", "Pfad kopieren", "Umbenennen", "Löschen", "Aktualisieren",
  ]);
  menu.querySelector('[role="menuitem"]').dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "Escape", bubbles: true,
  }));
  file.dispatchEvent(new window.KeyboardEvent("keydown", { key: "ContextMenu", bubbles: true }));
  assert.equal(menu.classList.contains("hidden"), false);
  assert.equal(window.document.activeElement.textContent, "Öffnen");
});

test("Explorer rename context action calls the API and refreshes the tree", async (t) => {
  const { window, calls, files } = await makeRenderer();
  t.after(() => window.close());
  files.add("src/before.py");
  await window.eval("refreshTree()");
  const file = window.document.querySelector('.node[data-path="src/before.py"]');
  file.dispatchEvent(new window.MouseEvent("contextmenu", {
    bubbles: true, cancelable: true, clientX: 30, clientY: 40,
  }));
  window.document.querySelectorAll('#appContextMenu [role="menuitem"]')[4].click();
  await answerDialog(window, "src/after.py");
  await waitFor(() => calls.some((call) => call.path === "/api/rename"));
  await waitFor(() => window.document.querySelector('.node[data-path="src/after.py"]'));
  assert.deepEqual(
    calls.find((call) => call.path === "/api/rename").body,
    { src: "src/before.py", dst: "src/after.py" },
  );
  assert.equal(window.document.querySelector('.node[data-path="src/before.py"]'), null);
  assert.match(window.document.querySelector("#sbMsg").textContent, /Umbenannt: src\/after\.py/);
});

test("renaming an open dirty file preserves its tab and edits under the new path", async (t) => {
  const { window, calls, files } = await makeRenderer();
  t.after(() => window.close());
  files.add("src/before.py");
  await window.eval("refreshTree()");
  await window.eval('openFile("src/before.py")');
  await waitFor(() => window.document.querySelector('.tab[title="src/before.py"]'));
  const oldModel = window.monaco.editor.getModels()
    .find((model) => model.uri.toString().endsWith("src/before.py"));
  oldModel.setValue("unsaved after rename\n");
  const file = window.document.querySelector('.node[data-path="src/before.py"]');
  file.dispatchEvent(new window.MouseEvent("contextmenu", {
    bubbles: true, cancelable: true, clientX: 30, clientY: 40,
  }));
  window.document.querySelectorAll('#appContextMenu [role="menuitem"]')[4].click();
  await answerDialog(window, "src/after.py");

  await waitFor(() => window.document.querySelector('.tab[title="src/after.py"]'));
  const renamedModel = window.monaco.editor.getModels()
    .find((model) => model.uri.toString().endsWith("src/after.py"));
  assert.equal(oldModel.isDisposed(), true);
  assert.equal(renamedModel.getValue(), "unsaved after rename\n");
  assert.equal(window.document.querySelector('.tab[title="src/before.py"]'), null);

  await window.eval('saveTab("src/after.py")');
  await waitFor(() => calls.some((call) => call.path === "/api/file" && call.method === "POST"));
  const save = calls.find((call) => call.path === "/api/file" && call.method === "POST");
  assert.equal(save.body.path, "src/after.py");
  assert.equal(save.body.content, "unsaved after rename\n");
});

test("renaming a folder remaps open descendant tabs and their unsaved content", async (t) => {
  const { window, folders, files } = await makeRenderer();
  t.after(() => window.close());
  folders.add("src");
  files.add("src/nested.py");
  await window.eval("refreshTree()");
  await window.eval('openFile("src/nested.py")');
  await waitFor(() => window.document.querySelector('.tab[title="src/nested.py"]'));
  const oldModel = window.monaco.editor.getModels()
    .find((model) => model.uri.toString().endsWith("src/nested.py"));
  oldModel.setValue("kept under moved folder\n");

  window.document.querySelector('.node[data-path="src"]').dispatchEvent(new window.MouseEvent("contextmenu", {
    bubbles: true, cancelable: true, clientX: 30, clientY: 40,
  }));
  window.document.querySelectorAll('#appContextMenu [role="menuitem"]')[4].click();
  await answerDialog(window, "renamed");

  await waitFor(() => window.document.querySelector('.tab[title="renamed/nested.py"]'));
  const movedModel = window.monaco.editor.getModels()
    .find((model) => model.uri.toString().endsWith("renamed/nested.py"));
  assert.equal(oldModel.isDisposed(), true);
  assert.equal(movedModel.getValue(), "kept under moved folder\n");
  assert.equal(window.document.querySelector('.tab[title="src/nested.py"]'), null);
});

test("tabs and chat messages expose target-specific context actions", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  await window.eval(`(async () => { await openFile("src/first.py"); await openFile("src/second.py"); addMessage("assistant", "Eine Antwort"); })()`);
  await waitFor(() => window.document.querySelector('.tab[title="src/first.py"]'));
  const tab = window.document.querySelector('.tab[title="src/first.py"]');
  tab.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 20, clientY: 20 }));
  const tabItems = [...window.document.querySelectorAll('#appContextMenu [role="menuitem"]')].map((item) => item.textContent);
  assert.deepEqual(tabItems, ["Schließen", "Andere Tabs schließen", "Speichern", "Pfad kopieren", "Self-Review"]);
  const message = window.document.querySelector(".msg.assistant:last-child");
  message.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 20, clientY: 20 }));
  const messageItems = [...window.document.querySelectorAll('#appContextMenu [role="menuitem"]')].map((item) => item.textContent);
  assert.deepEqual(messageItems, ["Nachricht kopieren"]);
});

test("Explorer menu creates a file under the folder that was right-clicked", async (t) => {
  const { window, calls, files } = await makeRenderer();
  t.after(() => window.close());
  files.add("src/main.py");
  await window.eval("refreshTree()");
  const file = window.document.querySelector('.node[data-path="src/main.py"]');
  file.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 20, clientY: 20 }));
  window.document.querySelectorAll("#appContextMenu [role=menuitem]")[1].click();
  await waitFor(() => calls.some((call) => call.path === "/api/create"));
  assert.deepEqual(calls.find((call) => call.path === "/api/create").body, {
    path: "src/neue_datei.py", type: "file",
  });
});

test("tab context menu saves the captured non-active file and copies its path", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  await window.eval(`(async () => { await openFile("src/first.py"); await openFile("src/second.py"); })()`);
  await waitFor(() => window.document.querySelector('.tab[title="src/first.py"]'));
  const firstModel = window.monaco.editor.getModels().find((model) => model.uri.toString().endsWith("src/first.py"));
  firstModel.onChange();
  const firstTab = window.document.querySelector('.tab[title="src/first.py"]');
  firstTab.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 10, clientY: 10 }));
  window.document.querySelectorAll("#appContextMenu [role=menuitem]")[2].click();
  await waitFor(() => calls.some((call) => call.path === "/api/file" && call.method === "POST"));
  assert.equal(calls.find((call) => call.path === "/api/file" && call.method === "POST").body.path, "src/first.py");
  await waitFor(() => window.document.querySelector('.tab[title="src/first.py"]'));
  let copied = "";
  Object.defineProperty(window.navigator, "clipboard", { configurable: true, value: { writeText: async (value) => { copied = value; } } });
  window.document.querySelector('.tab[title="src/first.py"]').dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 10, clientY: 10 }));
  window.document.querySelectorAll("#appContextMenu [role=menuitem]")[3].click();
  await waitFor(() => copied === "src/first.py");
});

test("project context actions use the shared menu", async (t) => {
  const { window, projectStore } = await makeRenderer();
  t.after(() => window.close());
  projectStore.set("p-context", { id: "p-context", name: "Kontextprojekt", workspace: "C:/work", messages: [] });
  await window.eval("loadProjects()");
  window.document.querySelector("#projectCurrent").click();
  const project = window.document.querySelector('.proj-item[data-project-id="p-context"]');
  project.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 30, clientY: 40 }));
  assert.equal(window.document.querySelector("#appContextMenu").getAttribute("aria-label"), "Projekt: Kontextprojekt");
  assert.deepEqual([...window.document.querySelectorAll('#appContextMenu [role="menuitem"]')].map((item) => item.textContent), [
    "Öffnen", "Umbenennen", "Löschen",
  ]);
});

test("project context delete dispatches deletion after confirmation", async (t) => {
  const { window, calls, projectStore } = await makeRenderer();
  t.after(() => window.close());
  projectStore.set("p-context-delete", {
    id: "p-context-delete", name: "Zu löschendes QA-Projekt", workspace: "C:/qa/disposable", messages: [],
  });
  await window.eval("loadProjects()");
  window.document.querySelector("#projectCurrent").click();
  const project = window.document.querySelector('.proj-item[data-project-id="p-context-delete"]');
  project.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 30, clientY: 40 }));
  window.document.querySelector('#appContextMenu [role="menuitem"]:last-child').click();
  await waitFor(() => window.document.querySelector("#dialogTitle").textContent === "Projekt löschen");
  await answerDialog(window, "Ja, löschen");
  await waitFor(() => calls.some((call) => call.path === "/api/projects/p-context-delete" && call.method === "DELETE"));
  assert.equal(projectStore.has("p-context-delete"), false);
});

test("chat code blocks expose a copy-code action bound to the clicked message", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  await window.eval(`addMessage("assistant", '<pre><code>print(42)</code></pre>')`);
  let copied = "";
  Object.defineProperty(window.navigator, "clipboard", { configurable: true, value: { writeText: async (value) => { copied = value; } } });
  const code = window.document.querySelector(".msg.assistant:last-child code");
  code.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 15, clientY: 15 }));
  assert.deepEqual([...window.document.querySelectorAll('#appContextMenu [role="menuitem"]')].map((item) => item.textContent), [
    "Code kopieren", "Nachricht kopieren",
  ]);
  window.document.querySelector('#appContextMenu [role="menuitem"]').click();
  await waitFor(() => copied === "print(42)");
});

test("file fallback sends no API requests before Electron verifies its backend", async (t) => {
  const { hosts, window } = await makeRenderer("file:///C:/Infliction/renderer/index.html");
  t.after(() => window.close());
  assert.deepEqual(hosts, []);
});

test("renderer reads Ollama status separately from backend liveness", async (t) => {
  const { calls, window } = await makeRenderer();
  t.after(() => window.close());
  assert.ok(calls.some((call) => call.path === "/api/health"));
  assert.ok(calls.some((call) => call.path === "/api/ollama/status"));
  assert.equal(window.document.querySelector("#ollamaText").textContent,
    "Ollama offline · Server nicht gestartet oder nicht erreichbar unter http://127.0.0.1:11434.");
});

test("knowledge panel searches the sourced database and loads playbooks", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="knowledge"]').click();
  await waitFor(() => calls.some((call) => call.path === "/api/knowledge/playbooks"));
  const select = window.document.querySelector("#kbPlaybook");
  await waitFor(() => select.options.length === 3);

  window.document.querySelector("#kbQuery").value = "REA";
  window.document.querySelector("#kbSearch").click();
  await waitFor(() => window.document.querySelector("#kbResults").textContent.includes("AbortController"));
  const results = window.document.querySelector("#kbResults").textContent;
  assert.match(results, /WINDOWS \/ REVERSE ENGINEERING/);
  assert.match(results, /PROGRAMMIEREN \/ SOFTWAREENTWICKLUNG/);
  assert.ok(calls.some((call) => call.path === "/api/knowledge/coding-search"
    && call.query.q === "REA"));

  select.value = "rea-triage";
  window.document.querySelector("#kbLoad").click();
  await waitFor(() => window.document.querySelector("#kbResults").textContent.includes("REA Read-only Triage"));
  assert.ok(calls.some((call) =>
    call.path === "/api/knowledge/playbook" && call.query.name === "rea-triage"));
});

test("lab panel opens an opt-in session and runs a logged action", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="lab"]').click();

  window.document.querySelector("#labPid").value = "4242";
  window.document.querySelector("#labName").value = "fixture.exe";
  window.document.querySelector("#labOpen").click();
  await waitFor(() => window.document.querySelector("#labToken").textContent.includes("lab-test-token"));

  const openCall = calls.find((call) => call.path === "/api/lab/control" && call.body.action === "open");
  assert.equal(openCall.body.pid, 4242);
  assert.equal(openCall.body.origin, "fixture");
  assert.equal(openCall.body.allow_write, false);

  window.document.querySelector("#labAction").value = "read";
  window.document.querySelector("#labAddress").value = "0x5000";
  window.document.querySelector("#labRun").click();
  await waitFor(() => calls.some((call) =>
    call.path === "/api/lab/control" && call.body.action === "read"
    && call.body.token === "lab-test-token"));
  await waitFor(() => window.document.querySelector("#labEvents").textContent.includes("lab_mutation"));
});

test("editor self-review button reviews the active file with grounded settings", async (t) => {
  const { window, selfReviewRequests } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector('[data-act="newFile"]').click();
  await answerDialog(window, "src/app.py");
  await waitFor(() => window.document.querySelector('.tab[title="src/app.py"]'));

  window.document.querySelector("#tabSelfReview").click();
  await waitFor(() => selfReviewRequests.length === 1);
  const request = selfReviewRequests[0];
  assert.deepEqual(request.files, ["src/app.py"]);
  assert.equal(request.project_id, "qa-project");
  assert.equal(request.think, false);
  assert.equal(request.num_ctx, 32768);
  assert.equal(request.temperature, 0.2);
  assert.equal(request.model, "qwythos-v2-mtp-q6k:latest");

  await waitFor(() => window.document.querySelector("#srStatus").textContent.includes("verifizierte Befunde"));
  const results = window.document.querySelector("#srResults");
  assert.match(results.textContent, /src\/app\.py:3/);
  assert.match(results.textContent, /Belegstelle/);
  // Modellinhalte bleiben Text: kein unescaped HTML aus dem Review-Report.
  assert.equal(results.querySelector("img"), null);
  assert.ok(results.textContent.includes('onerror="alert(1)"'));
});

test("self-review panel reviews selected files and shows backend errors safely", async (t) => {
  const { window, selfReviewRequests } = await makeRenderer();
  t.after(() => window.close());

  for (const name of ["src/a.py", "boom.py"]) {
    window.document.querySelector('[data-act="newFile"]').click();
    await answerDialog(window, name);
    await waitFor(() => window.document.querySelector(`.tab[title="${name}"]`));
  }

  window.document.querySelector('[data-panel="selfreview"]').click();
  await waitFor(() => window.document.querySelectorAll("#srFiles input").length === 2);
  for (const box of window.document.querySelectorAll("#srFiles input")) {
    box.checked = true;
    box.dispatchEvent(new window.Event("change", { bubbles: true }));
  }
  window.document.querySelector("#srRun").click();
  await waitFor(() => selfReviewRequests.length === 1);
  assert.deepEqual(selfReviewRequests[0].files, ["src/a.py", "boom.py"]);

  await waitFor(() => window.document.querySelector("#srStatus").textContent.includes("Modell nicht erreichbar"));
  assert.match(window.document.querySelector("#srResults").textContent, /Modell nicht erreichbar/);
});

test("self-review refuses dirty files before calling the API", async (t) => {
  const { window, selfReviewRequests } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector('[data-act="newFile"]').click();
  await answerDialog(window, "src/dirty.py");
  await waitFor(() => window.document.querySelector('.tab[title="src/dirty.py"]'));

  const model = window.monaco.editor.getModels()
    .find((item) => item.uri.toString().includes("dirty.py"));
  assert.ok(model, "Monaco-Modell der Datei fehlt");
  model.getValue = () => "geänderter inhalt";
  model.onChange();
  window.document.querySelector("#tabSelfReview").click();

  assert.equal(selfReviewRequests.length, 0);
  assert.match(window.document.querySelector("#srStatus").textContent, /Bitte zuerst speichern/);

  model.getValue = () => "print('qa')\n";
  model.onChange();
  window.document.querySelector("#tabSelfReview").click();
  await waitFor(() => selfReviewRequests.length === 1);
});

test("self-review refuses to run without an active project", async (t) => {
  const { window, selfReviewRequests } = await makeRenderer(
    "http://127.0.0.1:8377/", [], null, true,
  );
  t.after(() => window.close());

  window.eval("runSelfReview(['a.py'])");
  assert.equal(selfReviewRequests.length, 0);
  assert.match(window.document.querySelector("#srStatus").textContent, /Kein aktives Projekt/);
});

test("active-file button overrides stale selection and reports zero verified findings", async (t) => {
  const { window, selfReviewRequests } = await makeRenderer();
  t.after(() => window.close());

  for (const name of ["clean.py", "second.py"]) {
    window.document.querySelector('[data-act="newFile"]').click();
    await answerDialog(window, name);
    await waitFor(() => window.document.querySelector(`.tab[title="${name}"]`));
  }

  window.document.querySelector('[data-panel="selfreview"]').click();
  await waitFor(() => window.document.querySelectorAll("#srFiles input").length === 2);
  for (const box of window.document.querySelectorAll("#srFiles input")) {
    box.checked = true;
    box.dispatchEvent(new window.Event("change", { bubbles: true }));
  }

  window.document.querySelector("#srActive").click();
  await waitFor(() => selfReviewRequests.length === 1);
  assert.deepEqual(selfReviewRequests[0].files, ["second.py"]);

  await waitFor(() => window.document.querySelector("#srStatus").textContent.includes("0 verifizierte Befunde"));
  const results = window.document.querySelector("#srResults");
  assert.match(results.textContent, /Keine verifizierten Befunde/);
  assert.match(results.textContent, /Verworfen \(1\)/);
});

test("self-review deduplicates and caps files and renders malformed responses as text", async (t) => {
  const { window, selfReviewRequests } = await makeRenderer();
  t.after(() => window.close());

  const many = Array.from({ length: 45 }, (_, index) => `f${index}.py`);
  many[1] = many[0];
  window.eval(`runSelfReview(${JSON.stringify(many)})`);
  await waitFor(() => selfReviewRequests.length === 1);
  assert.equal(selfReviewRequests[0].files.length, 40);
  assert.equal(new Set(selfReviewRequests[0].files).size, 40);
  await waitFor(() => window.document.querySelector("#srStatus").textContent.includes("verifizierte Befunde"));

  window.eval("runSelfReview(['broken.py'])");
  await waitFor(() => window.document.querySelector("#srStatus").textContent.includes("Self-Review fehlgeschlagen"));
  assert.match(window.document.querySelector("#srResults").textContent, /gültigen Review-Report/);

  window.eval("runSelfReview(['xsserr.py'])");
  await waitFor(() => window.document.querySelector("#srStatus").textContent.includes("Modelltfehler"));
  const results = window.document.querySelector("#srResults");
  assert.equal(results.querySelector("img"), null);
  assert.ok(results.textContent.includes('onerror="alert(1)"'));
});

test("self-review refresh drops stale selection after a tab closes", async (t) => {
  const { window, selfReviewRequests } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector('[data-act="newFile"]').click();
  await answerDialog(window, "src/gone.py");
  await waitFor(() => window.document.querySelector('.tab[title="src/gone.py"]'));

  window.document.querySelector('[data-panel="selfreview"]').click();
  await waitFor(() => window.document.querySelectorAll("#srFiles input").length === 1);
  const box = window.document.querySelector("#srFiles input");
  box.checked = true;
  box.dispatchEvent(new window.Event("change", { bubbles: true }));

  await window.eval("closeTab('src/gone.py', true)");
  window.document.querySelector("#srRefresh").click();
  assert.equal(window.document.querySelectorAll("#srFiles input").length, 0);

  window.document.querySelector("#srRun").click();
  assert.match(window.document.querySelector("#srStatus").textContent, /Keine Datei ausgewählt/);
  assert.equal(selfReviewRequests.length, 0);
});

test("production chat starts the configured Qwen profile on demand", async (t) => {
  const { window, calls, chatRequests } = await makeRenderer(undefined, [], null, false, "", false, [], {running:false}, undefined, true);
  t.after(() => window.close());
  window.document.querySelector("#input").value = "Hello";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  const start = calls.find(call => call.path === "/api/llama-cpp/start");
  assert.match(start.body.model_path, /^C:\\AIModels\\Qwen4-35B/);
  assert.match(start.body.mmproj_path, /^C:\\AIModels\\Qwen4-35B.*mmproj-BF16/);
  assert.match(chatRequests[0].model, /^llama\.cpp::Qwen4-35B/);
});

test("production Gemma selection starts its own model and projector", async (t) => {
  const { window, calls, chatRequests } = await makeRenderer(undefined, [], null, false, "", false, [], {running:false}, undefined, true);
  t.after(() => window.close());
  const profile = window.document.querySelector("#llamaModelProfile");
  profile.value = "gemma4";
  profile.dispatchEvent(new window.Event("change", {bubbles:true}));
  window.document.querySelector("#input").value = "Hello";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  const start = calls.find(call => call.path === "/api/llama-cpp/start");
  assert.match(start.body.model_path, /^C:\\AIModels\\Gemma4-12B/);
  assert.match(start.body.mmproj_path, /^C:\\AIModels\\Gemma4-12B.*mmproj-Gemma4/);
  assert.equal(start.body.spec_type, "none");
  assert.match(chatRequests[0].model, /^llama\.cpp::Gemma4-12B/);
});

test("migrates saved Qwen and Gemma HDD paths to SSD without changing projector settings", async (t) => {
  const qwenSettings = {
    model: "llama.cpp::Qwen4-35B-A3B-abliterated-UD-Q3_K_XL-00001-of-00002",
    llamaCpp: {
      profile: "qwen4",
      serverPath: "F:\\AIModels\\llama.cpp\\b13357\\llama-server.exe",
      modelPath: "F:\\AIModels\\Qwen4-35B-A3B-Abliterated-UD-Q3_K_XL\\UD-Q3_K_XL\\Qwen4-35B-A3B-abliterated-UD-Q3_K_XL-00001-of-00002.gguf",
      mmprojPath: "F:\\AIModels\\Qwen4-35B-A3B-Abliterated-UD-Q3_K_XL\\mmproj-BF16.gguf",
    },
  };
  const qwen = await makeRenderer(undefined, [], qwenSettings, false, "", false, [], {running:false}, undefined, true);
  t.after(() => qwen.window.close());
  qwen.window.document.querySelector("#input").value = "Qwen path migration";
  qwen.window.document.querySelector("#btnSend").click();
  await waitFor(() => qwen.chatRequests.length === 1);
  const qwenStart = qwen.calls.find(call => call.path === "/api/llama-cpp/start");
  assert.match(qwenStart.body.model_path, /^C:\\AIModels\\Qwen4-35B/);
  assert.equal(qwenStart.body.mmproj_offload, false);

  const gemmaSettings = {
    model: "llama.cpp::Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M",
    llamaCpp: {
      profile: "gemma4",
      serverPath: "F:\\AIModels\\llama.cpp\\b13357\\llama-server.exe",
      modelPath: "F:\\AIModels\\Gemma4-12B-QAT-Uncensored-Balanced-Q4_K_M\\Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M.gguf",
      mmprojPath: "F:\\AIModels\\Gemma4-12B-QAT-Uncensored-Balanced-Q4_K_M\\mmproj-Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-BF16.gguf",
    },
  };
  const gemma = await makeRenderer(undefined, [], gemmaSettings, false, "", false, [], {running:false}, undefined, true);
  t.after(() => gemma.window.close());
  gemma.window.document.querySelector("#input").value = "Gemma path migration";
  gemma.window.document.querySelector("#btnSend").click();
  await waitFor(() => gemma.chatRequests.length === 1);
  const gemmaStart = gemma.calls.find(call => call.path === "/api/llama-cpp/start");
  assert.match(gemmaStart.body.model_path, /^C:\\AIModels\\Gemma4-12B/);
  assert.equal(gemmaStart.body.mmproj_offload, true);
});

test("legacy chat fixture preserves sampling settings", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());
  const topP = window.document.querySelector("#setTopP");
  topP.value = "0.73";
  topP.dispatchEvent(new window.Event("input", { bubbles: true }));
  const topK = window.document.querySelector("#setTopK");
  topK.value = "31";
  topK.dispatchEvent(new window.Event("change", { bubbles: true }));
  const seed = window.document.querySelector("#setSeed");
  seed.value = "7";
  seed.dispatchEvent(new window.Event("change", { bubbles: true }));
  window.document.querySelector("#input").value = "Use the default model";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.equal(chatRequests[0].model, "qwythos-v2-mtp-q6k:latest");
  assert.equal(chatRequests[0].top_p, 0.73);
  assert.equal(chatRequests[0].top_k, 31);
  assert.equal(chatRequests[0].seed, 7);
  const saved = JSON.parse(window.localStorage.getItem("infliction.settings"));
  assert.equal(saved.top_k, 31);
  assert.equal(saved.seed, 7);
});

test("chat retention preference persists and is sent with local model requests", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());
  const keepAlive = window.document.querySelector("#setKeepAlive");
  assert.ok(keepAlive, "model retention setting should be available");
  keepAlive.value = "30m";
  keepAlive.dispatchEvent(new window.Event("change", { bubbles: true }));
  window.document.querySelector("#input").value = "Keep the local model available";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.equal(chatRequests[0].keep_alive, "30m");
  assert.equal(JSON.parse(window.localStorage.getItem("infliction.settings")).keepAlive, "30m");
});

test("chat sends persisted JSON Schema output mode when configured", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());
  const schema = { type: "object", properties: { answer: { type: "string" } }, required: ["answer"] };
  const field = window.document.querySelector("#outputSchema");
  field.value = JSON.stringify(schema);
  field.dispatchEvent(new window.Event("change", { bubbles: true }));
  window.document.querySelector("#input").value = "Return a JSON answer";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.deepEqual(chatRequests[0].output_schema, schema);
  assert.equal(JSON.parse(window.localStorage.getItem("infliction.settings")).outputSchemaText,
    JSON.stringify(schema));
});

test("remote model selection shows its configured context ceiling and unknown state", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], null, false, "", false, [{
    id: "openrouter::model:free", label: "OpenRouter · model:free", provider: "openrouter",
    context_window: 8192, context_limit_source: "configured",
    capability_status: "configured", capability_matrix: {
      vision: { value: null, status: "unknown" },
      streaming: { value: true, status: "configured", model_verified: false },
      structured_output: { value: false, status: "unsupported", model_verified: false },
    },
  }]);
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector('#setModel option[value="openrouter::model:free"]'));
  const option = window.document.querySelector('#setModel option[value="openrouter::model:free"]');
  assert.match(option.textContent, /8\.192 ctx/);
  assert.doesNotMatch(option.textContent, /JSON-Schema-API/);
  assert.match(option.title, /Kontextlimit: 8192 Tokens, konfiguriert/);
  assert.match(option.title, /Strukturierte Ausgabe: im Adapter nicht unterstützt/);
});

test("remote model selection labels discovered OpenRouter context metadata", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], null, false, "", false, [{
    id: "openrouter::author/model:free", label: "OpenRouter · model:free",
    provider: "openrouter", context_window: 32768, context_limit_source: "discovered",
    capability_status: "configured", capability_matrix: {},
  }]);
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector('#setModel option[value="openrouter::author/model:free"]'));
  const option = window.document.querySelector('#setModel option[value="openrouter::author/model:free"]');
  assert.match(option.textContent, /32\.768 ctx/);
  assert.match(option.title, /Kontextlimit: 32768 Tokens, laut OpenRouter-Modellmetadaten/);
});

test("local Ollama selection labels the model context limit and its source", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], null, false, "", false, [{
    id: "qwythos-v2-mtp-q6k:latest", label: "Qwythos Q6", provider: "ollama",
    context_window: 1048576, context_limit_source: "reported",
    capability_status: "reported", capabilities: ["completion", "tools"],
    capability_matrix: {}, tool_calling: true, vision: true,
    template_status: "tool_aware", template_sha256: "a".repeat(64),
  }]);
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector('#setModel option[value="qwythos-v2-mtp-q6k:latest"]'));
  const option = window.document.querySelector('#setModel option[value="qwythos-v2-mtp-q6k:latest"]');
  assert.match(option.textContent, /1\.048\.576 ctx/);
  assert.match(option.title, /Modelllimit: 1048576 Tokens, laut Ollama-Modellmetadaten/);
});

test("llama.cpp model selection distinguishes configured capabilities", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], null, false, "", false, [{
    id: "llama.cpp::local-model", label: "llama.cpp · local-model", provider: "llama.cpp",
    capability_status: "configured", capabilities: ["tools", "vision"],
    capability_matrix: {
      streaming: { value: true, status: "configured", model_verified: false },
      structured_output: { value: true, status: "configured", model_verified: false },
    },
    template_status: "fingerprinted", template_sha256: "c".repeat(64),
    tool_calling: true, vision: true,
  }]);
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector('#setModel option[value="llama.cpp::local-model"]'));
  const option = window.document.querySelector('#setModel option[value="llama.cpp::local-model"]');
  assert.match(option.textContent, /Tools · Vision/);
  assert.match(option.textContent, /Stream-API · JSON-Schema-API/);
  assert.match(option.textContent, /GGUF-Template gehasht/);
  assert.match(option.title, /Streaming: API konfiguriert; Modell-E2E offen/);
  assert.match(option.title, /Lokale Runtime konfiguriert: tools, vision/);
  assert.match(option.title, new RegExp(`Template SHA-256: ${"c".repeat(64)}`));
});

test("Ollama model selection exposes the inspected chat template fingerprint", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], null, false, "", false, [{
    id: "custom/model:latest", label: "Custom model", provider: "ollama",
    capability_status: "reported", capabilities: ["completion", "tools"],
    template_status: "tool_aware", template_sha256: "a".repeat(64),
    tool_calling: true, vision: false,
  }]);
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector('#setModel option[value="custom/model:latest"]'));
  const option = window.document.querySelector('#setModel option[value="custom/model:latest"]');
  assert.match(option.textContent, /Template geprüft/);
  assert.match(option.title, new RegExp(`Template SHA-256: ${"a".repeat(64)}`));
});

test("Ollama model selection explains a reported tools capability blocked by its template", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], null, false, "", false, [{
    id: "qwythos-v2-mtp-q6k:latest", label: "Qwythos Q6", provider: "ollama",
    capability_status: "reported", capabilities: ["completion", "tools", "vision"],
    template_status: "no_tool_marker", template_sha256: "b".repeat(64),
    tool_calling: false, vision: true,
    capability_matrix: {
      tools: { value: false, status: "incompatible_template", model_verified: false },
    },
  }]);
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector('#setModel option[value="qwythos-v2-mtp-q6k:latest"]'));
  const option = window.document.querySelector('#setModel option[value="qwythos-v2-mtp-q6k:latest"]');
  assert.match(option.textContent, /kein Tool-Calling/);
  assert.match(option.textContent, /Template ohne Tools/);
  assert.match(option.title, /Template ist nicht mit Tool-Calling kompatibel/);
});

test("llama.cpp settings default to the installed local runtime and persist", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  assert.equal(
    window.document.querySelector("#llamaServerPath").value,
    "F:\\AIModels\\llama.cpp\\b13357\\llama-server.exe",
  );
  window.document.querySelector("#llamaContext").value = "4096";
  window.document.querySelector("#llamaGpuLayers").value = "auto";
  window.document.querySelector("#llamaGpuFitTarget").value = "1536";
  window.document.querySelector("#llamaFitContextMin").value = "2048";
  window.document.querySelector("#llamaFlashAttention").value = "on";
  window.document.querySelector("#llamaCacheTypeK").value = "q8_0";
  window.document.querySelector("#llamaCacheTypeV").value = "q8_0";
  window.document.querySelector("#llamaCachePrompt").checked = true;
  window.document.querySelector("#llamaCacheReuse").value = "128";
  window.document.querySelector("#llamaContext").dispatchEvent(new window.Event("change"));
  const saved = JSON.parse(window.localStorage.getItem("infliction.settings"));
  assert.equal(saved.llamaCpp.context, 4096);
  assert.equal(saved.llamaCpp.gpuLayers, "auto");
  assert.equal(saved.llamaCpp.gpuFitTargetMiB, 1536);
  assert.equal(saved.llamaCpp.fitContextMin, 2048);
  assert.equal(saved.llamaCpp.flashAttention, "on");
  assert.equal(saved.llamaCpp.cacheTypeK, "q8_0");
  assert.equal(saved.llamaCpp.cacheTypeV, "q8_0");
  assert.equal(saved.llamaCpp.cachePrompt, true);
  assert.equal(saved.llamaCpp.cacheReuse, 128);
  window.close();

  const restored = await makeRenderer(undefined, [], saved);
  t.after(() => restored.window.close());
  assert.equal(restored.window.document.querySelector("#llamaContext").value, "4096");
  assert.equal(restored.window.document.querySelector("#llamaGpuLayers").value, "auto");
  assert.equal(restored.window.document.querySelector("#llamaGpuFitTarget").value, "1536");
  assert.equal(restored.window.document.querySelector("#llamaFitContextMin").value, "2048");
  assert.equal(restored.window.document.querySelector("#llamaFlashAttention").value, "on");
  assert.equal(restored.window.document.querySelector("#llamaCacheTypeK").value, "q8_0");
  assert.equal(restored.window.document.querySelector("#llamaCacheTypeV").value, "q8_0");
  assert.equal(restored.window.document.querySelector("#llamaCachePrompt").checked, true);
  assert.equal(restored.window.document.querySelector("#llamaCacheReuse").value, "128");
});

test("llama.cpp status preserves an actionable memory failure after startup exits", async (t) => {
  const { window } = await makeRenderer(
    undefined, [], null, false, "", false, [], {
      running: false,
      failure_kind: "out_of_memory",
      failure_message: "llama-server wurde wegen eines Speicher- oder VRAM-Fehlers beendet.",
      failure_detail: "CUDA error: out of memory while allocating KV cache",
      log_path: "C:/temp/llama.log",
      resource_peaks: {
        process_memory_bytes: 1_073_741_824,
        process_vram_bytes: 1_073_741_824,
        kv_cache_bytes: 67_108_864,
      },
    },
  );
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector("#llamaRuntimeStatus").textContent.includes("out of memory"));
  assert.match(window.document.querySelector("#llamaRuntimeStatus").textContent, /VRAM-Fehler/);
  assert.match(window.document.querySelector("#llamaRuntimeStatus").textContent, /C:\/temp\/llama\.log/);
  assert.match(window.document.querySelector("#llamaRuntimeStatus").textContent, /VRAM-Spitze 1\.0 GiB/);
  assert.match(window.document.querySelector("#llamaRuntimeStatus").textContent, /KV-Spitze 64\.0 MiB/);
});

test("llama.cpp status shows measured KV allocation by backend", async (t) => {
  const { window } = await makeRenderer(undefined, [], null, false, "", false, [], {
    running: true,
    healthy: true,
    model_id: "Qwythos-Q6",
    context: 8192,
    gpu_layers: 22,
    gpu_fit_target_mib: 1024,
    flash_attention: "auto",
    cache_type_k: "q8_0",
    cache_type_v: "f16",
    cache_prompt: true,
    cache_reuse: 0,
    fit_context_min: 4096,
    base_url: "http://127.0.0.1:9931/v1",
    kv_cache: {
      buffers: [{ backend: "CUDA0", size_bytes: 67_108_864, size_mib: 64 }],
      buffer_bytes: 67_108_864,
      reported_total_bytes: 67_108_864,
    },
    prompt_cache_metrics: {
      processed_tokens_total: 1200,
      reused_tokens_total: 800,
      reuse_ratio: 0.4,
    },
    slots: {
      slot_count: 2,
      slots: [
        { id: 0, n_prompt_tokens_cache: 12, is_processing: false },
        { id: 1, is_processing: false },
      ],
      cached_prompt_tokens_total: 12,
    },
    resource_peaks: {
      process_memory_bytes: 3_221_225_472,
      process_vram_bytes: 2_147_483_648,
      kv_cache_bytes: 134_217_728,
    },
  });
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector("#llamaRuntimeStatus").textContent.includes("KV-Puffer"));
  const status = window.document.querySelector("#llamaRuntimeStatus").textContent;
  assert.match(status, /KV-Puffer 64\.0 MiB \(CUDA0 64\.0 MiB\)/);
  assert.match(status, /KV-Nutzdaten 64\.0 MiB/);
  assert.match(status, /RAM-Spitze 3\.0 GiB/);
  assert.match(status, /VRAM-Spitze 2\.0 GiB/);
  assert.match(status, /KV-Spitze 128\.0 MiB/);
  assert.match(status, /Prompt-Cache kumulativ 800 Tokens wiederverwendet \(40\.0 %\)/);
  assert.match(status, /Slots 2/);
});

test("llama.cpp status shows live GPU memory and available reserve", async (t) => {
  const { window } = await makeRenderer(undefined, [], null, false, "", false, [], {
    running: true,
    healthy: true,
    model_id: "Qwythos-Q4",
    context: 4096,
    gpu_layers: 35,
    gpu_fit_target_mib: 2048,
    flash_attention: "on",
    cache_type_k: "q8_0",
    cache_type_v: "q8_0",
    cache_prompt: true,
    cache_reuse: 0,
    fit_context_min: 2048,
    base_url: "http://127.0.0.1:9931/v1",
    gpu_memory: {
      total_bytes: 24 * 1073741824,
      used_bytes: 10 * 1073741824,
      free_bytes: 14 * 1073741824,
      reserve_target_bytes: 2 * 1073741824,
      reserve_headroom_bytes: 12 * 1073741824,
      source: "nvidia-smi",
    },
    resource_peaks: {
      process_vram_bytes: 10 * 1073741824,
    },
  });
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector("#llamaRuntimeStatus").textContent.includes("GPU-Speicher"));
  const status = window.document.querySelector("#llamaRuntimeStatus").textContent;
  assert.match(status, /GPU-Speicher 10\.0 GiB \/ 24\.0 GiB belegt \(14\.0 GiB frei\)/);
  assert.match(status, /Reserve-Ziel 2\.0 GiB/);
  assert.match(status, /Reserve-Puffer 12\.0 GiB/);
  assert.match(status, /VRAM-Spitze 10\.0 GiB/);
});

test("invalid saved llama.cpp cache settings fall back to supported defaults", async (t) => {
  const { window } = await makeRenderer(undefined, [], {
    llamaCpp: {
      flashAttention: "maybe", cacheTypeK: "q2_0", cacheTypeV: "",
      cachePrompt: false, cacheReuse: 128,
    },
  });
  t.after(() => window.close());
  assert.equal(window.document.querySelector("#llamaFlashAttention").value, "auto");
  assert.equal(window.document.querySelector("#llamaCacheTypeK").value, "f16");
  assert.equal(window.document.querySelector("#llamaCacheTypeV").value, "f16");
  assert.equal(window.document.querySelector("#llamaCachePrompt").checked, false);
  assert.equal(window.document.querySelector("#llamaCacheReuse").value, "0");
});

test("corrupt stored sampling settings are clamped before the UI and chat request", async (t) => {
  const { window, chatRequests } = await makeRenderer(undefined, [], {
    temperature: 999, top_p: 9, top_k: 0, seed: "invalid", keepAlive: "forever",
  });
  t.after(() => window.close());
  assert.equal(window.document.querySelector("#tempVal").textContent, "1.5");
  assert.equal(window.document.querySelector("#setTemp").value, "1.5");
  assert.equal(window.document.querySelector("#topPVal").textContent, "1.00");
  assert.equal(window.document.querySelector("#setTopP").value, "1");
  assert.equal(window.document.querySelector("#setTopK").value, "1");
  assert.equal(window.document.querySelector("#setSeed").value, "");
  assert.equal(window.document.querySelector("#setKeepAlive").value, "10m");

  window.document.querySelector("#input").value = "Temperatur pruefen";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.equal(chatRequests[0].temperature, 1.5);
  assert.equal(chatRequests[0].top_p, 1);
  assert.equal(chatRequests[0].top_k, 1);
  assert.equal(chatRequests[0].seed, null);
  assert.equal(chatRequests[0].keep_alive, "10m");
});

test("legacy Qwythos default migrates to Q6 without replacing custom settings", async (t) => {
  const { window, chatRequests } = await makeRenderer("http://127.0.0.1:8377/", [], {
    model: "pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M",
  });
  t.after(() => window.close());
  window.document.querySelector("#input").value = "Use the migrated model";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.equal(chatRequests[0].model, "qwythos-v2-mtp-q6k:latest");
});

test("corrupt persisted settings cannot break renderer startup", async () => {
  for (const stored of [{ model: null }, { model: 42 }, { model: {} }, "not-an-object"]) {
    const { window, chatRequests } = await makeRenderer("http://127.0.0.1:8377/", [], stored);
    window.document.querySelector("#input").value = "After corrupt settings";
    window.document.querySelector("#btnSend").click();
    await waitFor(() => chatRequests.length === 1);
    assert.equal(chatRequests[0].model, "qwythos-v2-mtp-q6k:latest");
    window.close();
  }
});

test("old Q4 default migrates to Q6, while an explicitly selected Q4 remains", async (t) => {
  const oldR = await makeRenderer("http://127.0.0.1:8377/", [], {
    model: "qwythos-v2-q4km:latest", schemaVersion: 6,
  });
  oldR.window.document.querySelector("#input").value = "Old default";
  oldR.window.document.querySelector("#btnSend").click();
  await waitFor(() => oldR.chatRequests.length === 1);
  assert.equal(oldR.chatRequests[0].model, "qwythos-v2-mtp-q6k:latest");
  oldR.window.close();

  const kept = await makeRenderer("http://127.0.0.1:8377/", [], {
    model: "qwythos-v2-q4km:latest", schemaVersion: 7,
  });
  kept.window.document.querySelector("#input").value = "Chosen Q4 model";
  kept.window.document.querySelector("#btnSend").click();
  await waitFor(() => kept.chatRequests.length === 1);
  assert.equal(kept.chatRequests[0].model, "qwythos-v2-q4km:latest");
  kept.window.close();
});

test("saved Q4 without schemaVersion migrates to Q6 and stamps the new schema", async (t) => {
  const oldR = await makeRenderer("http://127.0.0.1:8377/", [], {
    model: "qwythos-v2-q4km:latest",
  });
  oldR.window.document.querySelector("#input").value = "No schema";
  oldR.window.document.querySelector("#btnSend").click();
  await waitFor(() => oldR.chatRequests.length === 1);
  assert.equal(oldR.chatRequests[0].model, "qwythos-v2-mtp-q6k:latest");
  assert.equal(
    JSON.parse(oldR.window.localStorage.getItem("infliction.settings")).schemaVersion,
    12,
  );
  oldR.window.close();
});

test("atmosphere effects default on and persist independent toggles", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const rain = window.document.querySelector("#setRainEffect");
  const flash = window.document.querySelector("#setCornerFlash");
  assert.ok(rain);
  assert.ok(flash);
  assert.equal(rain.checked, true);
  assert.equal(flash.checked, true);
  assert.ok(window.document.querySelector("canvas#weatherCanvas"));

  rain.checked = false;
  rain.dispatchEvent(new window.Event("change", { bubbles: true }));
  flash.checked = false;
  flash.dispatchEvent(new window.Event("change", { bubbles: true }));
  const saved = JSON.parse(window.localStorage.getItem("infliction.settings"));
  assert.equal(saved.rainEffect, false);
  assert.equal(saved.cornerFlash, false);
  assert.equal(saved.schemaVersion, 12);
});

test("numeric appearance commands persist without visible sliders", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const settings = { appearance:{} };
  let commits = 0;
  const controller = window.InflictionAppearance.create({
    settings, persistSettings:() => commits++, getMonaco:() => null, refreshMonaco:() => {}
  });
  assert.equal(controller.setNumeric("appearance.surface.editor", 61), true);
  assert.equal(settings.appearance.surfaces.editor, 61);
  assert.equal(controller.setNumeric("appearance.edge.topbar.width", 2.5), true);
  assert.equal(settings.appearance.edges.topbar.width, 2.5);
  assert.equal(controller.setNumeric("appearance.radius", 999), true);
  assert.equal(settings.appearance.radius, 24);
  assert.equal(controller.setNumeric("appearance.unknown", 1), false);
  assert.equal(commits, 3);
  assert.equal(window.document.querySelectorAll('input[type="range"]').length, 0);
});

test("appearance preset and custom palette update live and persist", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const preset = window.document.querySelector("#appearancePreset");
  assert.ok(preset);
  preset.value = "monochrome";
  preset.dispatchEvent(new window.Event("change", { bubbles: true }));
  assert.equal(window.document.documentElement.style.getPropertyValue("--violet"), "#a2a5ab");
  const theme = window.__monacoThemeCalls.findLast((entry) => entry.name === "infliction");
  assert.equal(theme.definition.rules[0].foreground, "e3e5e7");

  const accent = window.document.querySelector('[data-appearance-color="violet"]');
  accent.value = "#8f2cff";
  accent.dispatchEvent(new window.Event("input", { bubbles: true }));
  assert.equal(window.document.documentElement.style.getPropertyValue("--violet"), "#8f2cff");
  assert.equal(window.__monacoThemeCalls.findLast((entry) => entry.name === "infliction").definition.rules[8].foreground, "8f2cff");
  const saved = JSON.parse(window.localStorage.getItem("infliction.settings"));
  assert.equal(saved.appearance.preset, "custom");
  assert.equal(saved.appearance.colors.violet, "#8f2cff");
});

test("appearance clamps malformed saved values to the gothic defaults", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], {
    appearance: {
      preset: "unknown",
      colors: { violet: "url(javascript:alert(1))" },
      backgroundImage: "file:///C:/private/image.png",
      backgroundOpacity: 900,
      surfaces: { sidebar: -1, editor: 999, chat: "bad" },
      borderWidth: "invalid",
      radius: 200,
    },
  });
  t.after(() => window.close());
  assert.equal(window.document.documentElement.style.getPropertyValue("--violet"), "#a69aa1");
  assert.equal(window.document.documentElement.style.getPropertyValue("--sidebar-alpha"), "10%");
  assert.equal(window.document.documentElement.style.getPropertyValue("--editor-alpha"), "100%");
  assert.equal(window.document.documentElement.style.getPropertyValue("--user-border-width"), "1px");
  assert.equal(window.document.documentElement.style.getPropertyValue("--user-radius"), "24px");
  assert.equal(window.document.body.classList.contains("has-background-art"), false);
});

test("appearance surface sliders remain independent and edge controls persist", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const chat = window.document.querySelector('[data-appearance-surface="chat"]');
  chat.value = "68";
  chat.dispatchEvent(new window.Event("input", { bubbles: true }));
  const backgroundOpacity = window.document.querySelector("#appearanceBackgroundOpacity");
  backgroundOpacity.value = "70";
  backgroundOpacity.dispatchEvent(new window.Event("input", { bubbles: true }));
  const border = window.document.querySelector("#appearanceBorderWidth");
  border.value = "2.5";
  border.dispatchEvent(new window.Event("input", { bubbles: true }));
  const radius = window.document.querySelector("#appearanceRadius");
  radius.value = "12";
  radius.dispatchEvent(new window.Event("input", { bubbles: true }));
  assert.equal(window.document.documentElement.style.getPropertyValue("--chat-alpha"), "68%");
  assert.equal(window.document.documentElement.style.getPropertyValue("--sidebar-alpha"), "80%");
  assert.equal(window.document.documentElement.style.getPropertyValue("--wall-alpha"), "0.7");
  const saved = JSON.parse(window.localStorage.getItem("infliction.settings"));
  assert.equal(saved.appearance.surfaces.chat, 68);
  assert.equal(saved.appearance.backgroundOpacity, 70);
  assert.equal(saved.appearance.borderWidth, 2.5);
  assert.equal(saved.appearance.radius, 12);
});

test("appearance background is locally resized, persisted, and clearable", async (t) => {
  const { window } = await makeRenderer();
  const canvasPrototype = window.HTMLCanvasElement.prototype;
  const originalGetContext = canvasPrototype.getContext;
  t.after(() => { canvasPrototype.getContext = originalGetContext; window.close(); });
  window.createImageBitmap = async () => ({ width: 3840, height: 2160, close() {} });
  const canvasSizes = [];
  window.HTMLCanvasElement.prototype.getContext = function getContext() {
    return { fillRect() {}, drawImage() {} };
  };
  Object.defineProperty(window.HTMLCanvasElement.prototype, "toDataURL", {
    configurable: true,
    value() {
      canvasSizes.push([this.width, this.height]);
      return "data:image/jpeg;base64,AAAA";
    },
  });
  const input = window.document.querySelector("#appearanceBackgroundInput");
  const image = new window.File(["image"], "art.png", { type: "image/png" });
  Object.defineProperty(input, "files", { configurable: true, value: [image] });
  input.dispatchEvent(new window.Event("change", { bubbles: true }));
  await waitFor(() => window.document.querySelector("#appearanceImageStatus").textContent === "Hintergrund gespeichert.");
  assert.deepEqual(canvasSizes[0], [1920, 1080]);
  assert.equal(window.document.body.classList.contains("has-background-art"), true);
  assert.equal(JSON.parse(window.localStorage.getItem("infliction.settings")).appearance.backgroundImage, "data:image/jpeg;base64,AAAA");
  window.document.querySelector("#appearanceClearBackground").click();
  assert.equal(window.document.body.classList.contains("has-background-art"), false);
  assert.equal(JSON.parse(window.localStorage.getItem("infliction.settings")).appearance.backgroundImage, "");
});

test("invalid and oversized appearance images keep the saved background", async (t) => {
  const savedImage = "data:image/jpeg;base64,AAAA";
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], {
    appearance: { backgroundImage: savedImage },
  });
  t.after(() => window.close());
  const input = window.document.querySelector("#appearanceBackgroundInput");
  const status = window.document.querySelector("#appearanceImageStatus");
  Object.defineProperty(input, "files", { configurable: true, value: [{ type: "image/gif", size: 8 }] });
  input.dispatchEvent(new window.Event("change", { bubbles: true }));
  await waitFor(() => status.textContent.includes("PNG, JPEG oder WebP"));
  assert.equal(JSON.parse(window.localStorage.getItem("infliction.settings")).appearance.backgroundImage, savedImage);

  Object.defineProperty(input, "files", { configurable: true, value: [{ type: "image/png", size: 16 * 1024 * 1024 + 1 }] });
  input.dispatchEvent(new window.Event("change", { bubbles: true }));
  await waitFor(() => status.textContent.includes("kleiner als 16 MiB"));
  assert.equal(JSON.parse(window.localStorage.getItem("infliction.settings")).appearance.backgroundImage, savedImage);
});

test("appearance image encoding retries until the stored data URL is within its cap", async (t) => {
  const { window } = await makeRenderer();
  const canvasPrototype = window.HTMLCanvasElement.prototype;
  const originalGetContext = canvasPrototype.getContext;
  t.after(() => { canvasPrototype.getContext = originalGetContext; window.close(); });
  window.createImageBitmap = async () => ({ width: 1920, height: 1080, close() {} });
  let calls = 0;
  window.HTMLCanvasElement.prototype.getContext = () => ({ fillRect() {}, drawImage() {} });
  Object.defineProperty(window.HTMLCanvasElement.prototype, "toDataURL", {
    configurable: true,
    value() {
      calls += 1;
      return calls < 5
        ? `data:image/jpeg;base64,${"a".repeat(1_572_865)}`
        : "data:image/jpeg;base64,AAAA";
    },
  });
  const input = window.document.querySelector("#appearanceBackgroundInput");
  Object.defineProperty(input, "files", {
    configurable: true,
    value: [new window.File(["image"], "large.png", { type: "image/png" })],
  });
  input.dispatchEvent(new window.Event("change", { bubbles: true }));
  await waitFor(() => window.document.querySelector("#appearanceImageStatus").textContent === "Hintergrund gespeichert.");
  const saved = JSON.parse(window.localStorage.getItem("infliction.settings")).appearance.backgroundImage;
  assert.ok(saved.length <= 1_572_864);
  assert.equal(saved, "data:image/jpeg;base64,AAAA");
  assert.ok(calls >= 5);
});

test("appearance surface transparency changes backgrounds without fading content", () => {
  assert.match(cssSource, /#sidebar\s*\{\s*background:\s*color-mix\(/);
  assert.match(cssSource, /#editorArea\s*\{\s*background:\s*color-mix\(/);
  assert.match(cssSource, /#chatPanel\s*\{\s*background:\s*color-mix\(/);
  assert.doesNotMatch(cssSource, /#(?:sidebar|editorArea|chatPanel)\s*\{[^}]*\bopacity\s*:/s);
  assert.match(cssSource, /\*\s*\{\s*border-width:\s*var\(--user-border-width\)/);
});

test("default gothic background uses the supplied image as a packaged local asset", async () => {
  const background = await readFile(path.join(rendererDir, "assets", "gothic-portrait.png"));
  assert.ok(background.length > 100_000);
  assert.match(cssSource, /--default-atmosphere:\s*url\("assets\/gothic-portrait\.png"\)/);
  assert.match(cssSource, /body\s*\{[^}]*var\(--default-atmosphere\)/s);
  assert.match(cssSource, /body\.has-background-art\s*\{[^}]*var\(--appearance-background-art\)/s);
});

test("appearance migrates untouched old surface defaults so the new background can show", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], {
    appearance: { preset: "gothic", surfaces: { sidebar: 92, editor: 96, chat: 93 } },
  });
  t.after(() => window.close());
  assert.equal(window.document.documentElement.style.getPropertyValue("--sidebar-alpha"), "80%");
  assert.equal(window.document.documentElement.style.getPropertyValue("--editor-alpha"), "46%");
  assert.equal(window.document.documentElement.style.getPropertyValue("--chat-alpha"), "80%");
  assert.equal(JSON.parse(window.localStorage.getItem("infliction.settings")).appearance.schemaVersion, 5);
});

test("background overlay control updates the v2 wallpaper tint", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const root = window.document.documentElement;
  assert.equal(root.style.getPropertyValue("--overlay-top-alpha"), "16%");
  assert.equal(root.style.getPropertyValue("--overlay-bottom-alpha"), "22%");
  const overlay = window.document.querySelector("#appearanceOverlayOpacity");
  overlay.value = "60";
  overlay.dispatchEvent(new window.Event("input", { bubbles: true }));
  assert.equal(root.style.getPropertyValue("--overlay-top-alpha"), "43%");
  assert.equal(root.style.getPropertyValue("--overlay-bottom-alpha"), "60%");
  assert.match(uiV2CssSource, /#wallpaperLayer::after\s*\{[^}]*var\(--overlay-top-alpha[^}]*var\(--overlay-bottom-alpha/s);
});

test("ambient accent styling follows editable palette tokens", () => {
  const componentCss = cssSource.split("* { margin: 0; padding: 0; box-sizing: border-box; }")[1];
  assert.doesNotMatch(componentCss, /#[\da-f]{3,8}\b/i);
  assert.doesNotMatch(componentCss, /rgba?\(/i);
  assert.match(cssSource, /var\(--violet\)/);
  assert.match(cssSource, /var\(--violet-hot\)/);
});

test("drizzle color follows the editable cool palette token", async (t) => {
  const expose = `window.__atmosphereTest = {
    drawAtmosphere,
    setContext(value) { atmosphereContext = value; },
    setParticles(value) { atmosphereParticles = value; },
    setLastFrame(value) { atmosphereLastFrame = value; },
  };`;
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], null, false, expose);
  t.after(() => window.close());
  window.requestAnimationFrame = () => 1;
  window.document.documentElement.style.setProperty("--cold-pale", "#cceeff");
  const fills = [];
  window.__atmosphereTest.setContext({
    clearRect() {}, beginPath() {}, arc() {},
    fill() { fills.push({ color: this.fillStyle, alpha: this.globalAlpha }); },
  });
  window.__atmosphereTest.setParticles([{
    x: 10, y: 20, radius: 1.4,
    speed: 50, drift: 0, alpha: 0.3, phase: 0,
  }]);
  window.__atmosphereTest.setLastFrame(1000);
  window.__atmosphereTest.drawAtmosphere(1020);
  assert.equal(fills[0].color, "#cceeff");
  assert.equal(fills[0].alpha, 0.3);
});

test("drizzle draws visible round falling particles instead of streaks", async (t) => {
  const expose = `window.__atmosphereTest = {
    drawAtmosphere,
    setContext(value) { atmosphereContext = value; },
    setParticles(value) { atmosphereParticles = value; },
    setLastFrame(value) { atmosphereLastFrame = value; },
  };`;
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], null, false, expose);
  t.after(() => window.close());
  const drops = [];
  const lines = [];
  window.requestAnimationFrame = () => 1;
  window.__atmosphereTest.setContext({
    clearRect() {},
    beginPath() {},
    arc(...args) { drops.push(args); },
    ellipse() {},
    lineTo(...args) { lines.push(args); },
    fill() {},
  });
  window.__atmosphereTest.setParticles([{
    x: 10, y: 20, radius: 1.4,
    speed: 50, drift: 0, alpha: 0.3, phase: 0,
  }]);
  window.__atmosphereTest.setLastFrame(1000);
  window.__atmosphereTest.drawAtmosphere(1020);

  assert.equal(drops.length, 1);
  assert.ok(drops[0][2] >= 1 && drops[0][2] <= 2, "drop remains a compact visible circle");
  assert.equal(drops[0][3], 0);
  assert.equal(drops[0][4], Math.PI * 2);
  assert.equal(lines.length, 0);
});

test("atmosphere effects stay perceptible and respect explicit settings", async (t) => {
  const expose = `window.__atmosphereTest = {
    resizeAtmosphere,
    setCanvas(value) { atmosphereCanvas = value; },
    setContext(value) { atmosphereContext = value; },
    particles() { return atmosphereParticles; },
  };`;
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [], null, false, expose);
  t.after(() => window.close());
  window.__atmosphereTest.setCanvas({});
  window.__atmosphereTest.setContext({ setTransform() {} });
  window.__atmosphereTest.resizeAtmosphere();
  const particles = window.__atmosphereTest.particles();
  assert.ok(particles.length >= 190);
  assert.ok(particles.every((drop) => drop.radius >= 1.3 && drop.radius < 2.3));
  assert.ok(particles.every((drop) => drop.alpha >= 0.68));
  assert.match(appSource, /3500 \+ Math\.random\(\) \* 3000/);
  assert.match(uiV2CssSource, /\.weather-layer\s*\{[^}]*opacity:\s*1/s);
  assert.match(uiV2CssSource, /#weatherCanvas\s*\{\s*opacity:\s*1/s);
  assert.match(cssSource, /13%\s*\{\s*opacity:\s*\.72/);
  assert.doesNotMatch(appSource, /atmosphereMotion\.matches/);
});

async function answerDialog(window, value) {
  await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden"));
  window.document.querySelector("#dialogInput").value = value;
  window.document.querySelector("#dialogConfirm").click();
}

test("both explorer folder buttons create a folder through the API", async (t) => {
  const { window, calls, folders } = await makeRenderer();
  t.after(() => window.close());

  const buttons = [...window.document.querySelectorAll('[data-act="newFolder"]')];
  assert.equal(buttons.length, 2);
  for (const [index, button] of buttons.entries()) {
    button.click();
    await answerDialog(window, `qa/folder-${index}`);
    await waitFor(() => window.document.querySelector("#sbMsg").textContent
      === `Ordner erstellt: qa/folder-${index}`);
    assert.ok(calls.some((call) =>
      call.path === "/api/create" && call.body.path === `qa/folder-${index}`));
  }
  assert.deepEqual([...folders].sort(), ["qa/folder-0", "qa/folder-1"]);
});

test("new-file and save controls create and persist the editor file", async (t) => {
  const { window, calls, files } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-act="newFile"]').click();
  await answerDialog(window, "src/app.py");
  await waitFor(() => window.document.querySelector('.tab[title="src/app.py"]'));
  assert.equal(files.has("src/app.py"), true);

  window.document.querySelector('[data-act="save"]').click();
  await waitFor(() => calls.some((call) =>
    call.path === "/api/file" && call.method === "POST" && call.body.path === "src/app.py"));
});

test("save uses the loaded tab content while Monaco is still initializing", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector('[data-act="newFile"]').click();
  await answerDialog(window, "src/startup.py");
  await waitFor(() => window.document.querySelector('.tab[title="src/startup.py"]'));
  window.monaco = undefined;

  await window.eval("saveActive()");

  const save = calls.find((call) => call.path === "/api/file" && call.method === "POST");
  assert.equal(save?.body.path, "src/startup.py");
  assert.equal(save?.body.content, "print('qa')\n");
});

test("selecting a tree entry and using delete removes it through the API", async (t) => {
  const { window, calls, folders } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-act="newFolder"]').click();
  await answerDialog(window, "qa/remove-me");
  await waitFor(() => window.document.querySelector('.node[data-path="qa/remove-me"]'));

  window.document.querySelector('.node[data-path="qa/remove-me"]').click();
  window.document.querySelector('[data-act="delete"]').click();
  await answerDialog(window, "");
  await waitFor(() => calls.some((call) =>
    call.path === "/api/delete" && call.body.path === "qa/remove-me"));
  assert.equal(folders.has("qa/remove-me"), false);
});

test("refresh control reloads the workspace tree", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  const before = calls.filter((call) => call.path === "/api/tree").length;

  window.document.querySelector('[data-act="refresh"]').click();
  await waitFor(() => calls.filter((call) => call.path === "/api/tree").length > before);
});

test("live fs events refresh the tree and reload clean tabs but keep dirty edits", async (t) => {
  const { window, calls, fileContents } = await makeRenderer();
  t.after(() => window.close());

  fileContents.set("core/a.py", "alt = 1\n");
  fileContents.set("core/b.py", "sauber = 1\n");
  await window.eval(`openFile("core/a.py")`);
  await window.eval(`openFile("core/b.py")`);
  await waitFor(() => window.document.querySelector('.tab[title="core/b.py"]'));

  // a.py enthaelt eine lokale, ungespeicherte Aenderung.
  const dirtyModel = window.monaco.editor.getModels()
    .find((model) => model.uri.toString().includes("a.py"));
  assert.ok(dirtyModel, "Monaco-Modell der Datei fehlt");
  dirtyModel.getValue = () => "lokal = 2\n";
  dirtyModel.onChange();
  assert.ok(window.document.querySelector('.tab[title="core/a.py"]').classList.contains("dirty"));

  fileContents.set("core/a.py", "extern = 9\n");
  fileContents.set("core/b.py", "extern = 8\n");
  const fileReads = () => calls.filter(
    (call) => call.path === "/api/file" && call.method === "GET",
  );
  const beforeA = fileReads().filter((call) => call.query.path === "core/a.py").length;
  const beforeB = fileReads().filter((call) => call.query.path === "core/b.py").length;
  const beforeTree = calls.filter((call) => call.path === "/api/tree").length;
  await window.eval(`handleFsEvent({ seq: 1, kind: "modified", path: "core/a.py" })`);
  await window.eval(`handleFsEvent({ seq: 2, kind: "modified", path: "core/b.py" })`);

  await waitFor(() => fileReads().filter(
    (call) => call.query.path === "core/b.py",
  ).length > beforeB);
  assert.equal(fileReads().filter(
    (call) => call.query.path === "core/a.py",
  ).length, beforeA, "dirty Tab wurde neu geladen");
  assert.ok(calls.filter((call) => call.path === "/api/tree").length > beforeTree);
  assert.ok(window.document.querySelector('.tab[title="core/a.py"]').classList.contains("dirty"));
  assert.match(window.document.querySelector("#sbLive").textContent, /Live/);
});

test("live delete events close clean tabs and keep dirty ones", async (t) => {
  const { window, fileContents } = await makeRenderer();
  t.after(() => window.close());

  fileContents.set("core/gone.py", "x\n");
  fileContents.set("core/keep.py", "y\n");
  await window.eval(`openFile("core/gone.py")`);
  await window.eval(`openFile("core/keep.py")`);
  await waitFor(() => window.document.querySelector('.tab[title="core/keep.py"]'));

  const keepModel = window.monaco.editor.getModels()
    .find((model) => model.uri.toString().includes("keep.py"));
  assert.ok(keepModel, "Monaco-Modell der Datei fehlt");
  keepModel.getValue = () => "lokal\n";
  keepModel.onChange();

  await window.eval(`handleFsEvent({ seq: 1, kind: "deleted", path: "core/gone.py" })`);
  await window.eval(`handleFsEvent({ seq: 2, kind: "deleted", path: "core/keep.py" })`);
  await waitFor(() => !window.document.querySelector('.tab[title="core/gone.py"]'));

  assert.ok(window.document.querySelector('.tab[title="core/keep.py"]'));
  assert.match(window.document.querySelector("#sbMsg").textContent, /extern gelöscht/);
});

test("search runs against the workspace and opens a clicked result", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="search"]').click();
  window.document.querySelector("#grepPattern").value = "match";
  window.document.querySelector("#grepGlob").value = "*.py";
  window.document.querySelector("#grepRun").click();
  await waitFor(() => calls.some((call) => call.path === "/api/grep"));
  await waitFor(() => window.document.querySelector("#grepResults").textContent.includes("match found"));
  const search = calls.find((call) => call.path === "/api/grep");
  assert.deepEqual(search.query, { pattern: "match", glob: "*.py" });
  assert.match(window.document.querySelector("#grepResults").textContent, /match found/);
  window.document.querySelector("#grepResults .grep-hit").click();
  await waitFor(() => window.document.querySelector('.tab[title="src/app.py"]'));
  assert.ok(calls.some((call) => call.path === "/api/file" && call.method === "GET"));
});

test("modal overlays expose dialog and listbox semantics", async (t) => {
  const { window, files } = await makeRenderer();
  t.after(() => window.close());
  files.add("src/alpha.py");

  const unlock = window.document.querySelector("#unlockOverlay");
  assert.equal(unlock.getAttribute("role"), "dialog");
  assert.equal(unlock.getAttribute("aria-modal"), "true");
  assert.equal(unlock.getAttribute("aria-labelledby"), "unlockTitle");
  assert.ok(window.document.querySelector("#unlockTitle"));

  const quick = window.document.querySelector("#quickOpen");
  assert.equal(quick.getAttribute("role"), "dialog");
  assert.equal(quick.getAttribute("aria-modal"), "true");
  assert.ok(quick.getAttribute("aria-label") || quick.getAttribute("aria-labelledby"));
  assert.equal(window.document.querySelector("#qoList").getAttribute("role"), "listbox");

  window.document.querySelector('[data-act="refresh"]').click();
  await waitFor(() => window.document.querySelector('.node[data-path="src/alpha.py"]'));
  window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "p", ctrlKey: true, bubbles: true }));
  await waitFor(() => window.document.querySelector("#qoList .qo-item"));
  const option = window.document.querySelector("#qoList .qo-item");
  assert.equal(option.getAttribute("role"), "option");
  assert.equal(option.getAttribute("aria-selected"), "true");
});

test("quick-open shortcut filters workspace files and opens the selected result", async (t) => {
  const { window, calls, files } = await makeRenderer();
  t.after(() => window.close());
  files.add("src/alpha.py");
  files.add("docs/readme.md");
  window.document.querySelector('[data-act="refresh"]').click();
  await waitFor(() => window.document.querySelector('.node[data-path="src/alpha.py"]'));

  window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "p", ctrlKey: true, bubbles: true }));
  assert.equal(window.document.querySelector("#quickOpen").classList.contains("hidden"), false);
  const input = window.document.querySelector("#qoInput");
  input.value = "alpha";
  input.dispatchEvent(new window.Event("input", { bubbles: true }));
  const results = [...window.document.querySelectorAll("#qoList .qo-item")];
  assert.equal(results.length, 1);
  assert.match(results[0].textContent, /alpha\.py/);
  results[0].click();
  await waitFor(() => window.document.querySelector('.tab[title="src/alpha.py"]'));
  assert.equal(window.document.querySelector("#quickOpen").classList.contains("hidden"), true);
  assert.ok(calls.some((call) => call.path === "/api/file" && call.method === "GET" && call.query.path === "src/alpha.py"));
});

test("open-folder controls switch workspace using the selected path", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector('[data-act="openFolder"]').click();
  await waitFor(() => calls.some((call) =>
    call.path === "/api/workspace" && call.body.path === "D:/infliction-qa"));
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Workspace: D:/infliction-qa");
});

test("drive buttons switch the workspace to the selected drive", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());

  const drive = [...window.document.querySelectorAll("#driveBar .drive")]
    .find((button) => button.textContent === "D");
  assert.ok(drive);
  drive.click();
  await waitFor(() => calls.some((call) =>
    call.path === "/api/workspace" && call.body.path === "D:/"));
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Workspace: D:/");
});

test("workspace switch is cancelled if a chat starts while discard confirmation is pending", async (t) => {
  const { window, calls, chatRequests } = await makeRenderer();
  t.after(() => window.close());

  const drive = [...window.document.querySelectorAll("#driveBar .drive")]
    .find((button) => button.textContent === "D");
  drive.click();
  window.document.querySelector("#input").value = "Start a chat during workspace confirmation";
  window.document.querySelector("#btnSend").click();

  await waitFor(() => chatRequests.length === 1);
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.equal(calls.some((call) => call.path === "/api/workspace"), false);
});

test("chat cannot start while a workspace transition is in flight", async (t) => {
  const { window, calls, chatRequests, workspaceGate } = await makeRenderer();
  t.after(() => window.close());
  let releaseWorkspace;
  workspaceGate.promise = new Promise((resolve) => { releaseWorkspace = resolve; });

  const drive = [...window.document.querySelectorAll("#driveBar .drive")]
    .find((button) => button.textContent === "D");
  drive.click();
  await waitFor(() => calls.some((call) => call.path === "/api/workspace"));
  window.document.querySelector("#input").value = "Chat during workspace transition";
  window.document.querySelector("#btnSend").click();
  assert.equal(chatRequests.length, 0);
  assert.equal(
    window.document.querySelector("#sbMsg").textContent,
    "Bitte warte, bis der Wechsel abgeschlossen ist.",
  );

  releaseWorkspace();
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Workspace: D:/");
});

test("chat stream drops failed provider text and pseudo tool text and combines reflection chunks", async (t) => {
  const { window, calls, chatRequests } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector("#btnThink").click();
  window.document.querySelector("#btnReflect").click();
  const input = window.document.querySelector("#input");
  input.value = "Explain the change";
  window.document.querySelector("#btnSend").click();

  await waitFor(() => calls.some((call) => call.path === "/api/chat"));
  await waitFor(() => !window.document.querySelector("#btnSend").disabled);
  await waitFor(() => window.document.querySelector("#messages").textContent.includes("Final answer"));
  const assistantMessages = [...window.document.querySelectorAll("#messages .msg.assistant")];
  const answerMessages = assistantMessages.filter((message) =>
    message.textContent.includes("Final answer"));
  assert.equal(answerMessages.length, 1);
  const answerText = assistantMessages.map((message) => message.textContent).join(" ");
  assert.doesNotMatch(answerText, /discard this partial/);
  assert.doesNotMatch(answerText, /web_search/);
  assert.doesNotMatch(window.document.querySelector("#traceBody").textContent, /stale reasoning|stale reflection/);
  assert.equal(window.document.querySelectorAll("#traceBody .tr-reflection").length, 1);
  assert.equal(window.document.querySelector("#traceBody .tr-stream-text").textContent, "check done");
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /Modellrunde · 4\.2 s/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /erstes Signal 0\.9 s/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /Modell laden 300 ms/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /1200 Prompt-Tokens/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /88 wiederverwendete Prompt-Tokens/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /Prompt 310 ms/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /Generierung 2200 ms/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /Prompt 3870\.97 Token\/s/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /Generierung 36\.36 Token\/s/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /10\.0 GiB Modell/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /8\.0 GiB VRAM/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /6\.0 GiB Server-RAM/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /4\.0 GiB Server-VRAM/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /RAM-Spitze 8\.0 GiB/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /VRAM-Spitze 6\.0 GiB/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /KV-Puffer 0\.1 GiB/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /KV-Spitze 0\.1 GiB/);
  assert.match(window.document.querySelector("#traceBody .tr-metrics").textContent, /KV-Nutzdaten 0\.1 GiB/);
  assert.equal(chatRequests[0].think, true);
  assert.equal(chatRequests[0].reflections, false);
});

test("chat trace shows structured tool failure code and retryability", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector("#input").value = "Structured tool failure";
  window.document.querySelector("#btnSend").click();

  await waitFor(() => calls.some((call) => call.path === "/api/chat"));
  await waitFor(() => !window.document.querySelector("#btnSend").disabled);

  const trace = window.document.querySelector("#traceBody").textContent;
  assert.match(trace, /TARGET_UNAVAILABLE/);
  assert.match(trace, /nicht wiederholbar/);
  assert.match(trace, /No app is open/);
});

test("authoritative final replaces stale streamed answer after provider reset", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector("#input").value = "Correct stale streamed answer";
  window.document.querySelector("#btnSend").click();

  await waitFor(() => calls.some((call) => call.path === "/api/chat"));
  await waitFor(() => !window.document.querySelector("#btnSend").disabled);

  const assistant = [...window.document.querySelectorAll("#messages .msg.assistant")].at(-1);
  assert.match(assistant.textContent, /Verified summary for the selected file\./);
  assert.doesNotMatch(assistant.textContent, /Wrong report|unsupported claims/);
});

test("reasoning cycles through automatic, on, and off and sends the chosen mode", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());
  const send = async (index) => {
    window.document.querySelector("#input").value = `Reasoning mode ${index}`;
    window.document.querySelector("#btnSend").click();
    await waitFor(() => chatRequests.length === index);
    await waitFor(() => !window.document.querySelector("#btnSend").disabled);
  };
  assert.equal(window.document.querySelector("#btnThink").title, "Reasoning automatisch");
  await send(1);
  assert.equal(chatRequests[0].think, null);
  window.document.querySelector("#btnThink").click();
  await send(2);
  assert.equal(chatRequests[1].think, true);
  window.document.querySelector("#btnThink").click();
  await send(3);
  assert.equal(chatRequests[2].think, false);
  window.document.querySelector("#btnThink").click();
  assert.equal(window.document.querySelector("#btnThink").title, "Reasoning automatisch");
});

test("HTTP project errors show the server reason instead of a backend-offline hint", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector("#input").value = "Project no longer exists";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  await waitFor(() => !window.document.querySelector("#btnSend").disabled);

  assert.match(window.document.querySelector("#messages").textContent, /Projekt nicht gefunden/);
  assert.doesNotMatch(window.document.querySelector("#messages").textContent, /Backend läuft\?/);
});

test("an errored stream without a terminal event is shown as incomplete", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector("#input").value = "Fail after partial output";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  await waitFor(() => !window.document.querySelector("#btnSend").disabled);

  assert.match(window.document.querySelector("#messages").textContent, /Partial output/);
  assert.match(window.document.querySelector("#messages").textContent, /Provider connection dropped/);
  assert.doesNotMatch(window.document.querySelector("#sbMsg").textContent, /^Fertig$/);
});

test("creating a new project clears the previous chat history from the next request", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());
  const send = async (message) => {
    const input = window.document.querySelector("#input");
    input.value = message;
    window.document.querySelector("#btnSend").click();
    await waitFor(() => chatRequests.some((request) => request.message === message));
    await waitFor(() => !window.document.querySelector("#btnSend").disabled);
  };

  await send("Create a Discord bot");
  window.document.querySelector("#projectNew").click();
  await answerDialog(window, "Website project");
  await waitFor(() => window.document.querySelector("#projectName").textContent === "Website project");
  await send("Build a small website");

  assert.equal(chatRequests[1].project_id, "qa-project-2");
  assert.deepEqual(chatRequests[1].history, []);
});

test("switching projects restores its messages and sends only that project id", async (t) => {
  const { window, calls, chatRequests, projectStore } = await makeRenderer();
  t.after(() => window.close());

  for (const name of ["First project", "Second project"]) {
    window.document.querySelector("#projectNew").click();
    await answerDialog(window, name);
    await waitFor(() => window.document.querySelector("#projectName").textContent === name);
  }
  const firstProjectData = [...projectStore.values()].find((project) => project.name === "First project");
  assert.ok(firstProjectData);
  firstProjectData.messages = [
    { role: "user", content: "First project's saved request" },
    { role: "assistant", content: "First project's saved answer" },
  ];

  window.document.querySelector("#projectCurrent").click();
  const firstProject = [...window.document.querySelectorAll("#projectList .proj-item")]
    .find((item) => item.textContent.includes("First project"));
  assert.ok(firstProject);
  firstProject.click();
  await waitFor(() => window.document.querySelector("#projectName").textContent === "First project");
  await waitFor(() => calls.some((call) => call.path === `/api/projects/${firstProjectData.id}/activate`));
  await waitFor(() => window.document.querySelector("#messages").textContent.includes("First project's saved answer"));
  assert.ok(calls.some((call) => call.path === `/api/projects/${firstProjectData.id}/activate`));

  const input = window.document.querySelector("#input");
  input.value = "Continue this project";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.some((request) => request.message === "Continue this project"));
  const request = chatRequests.find((item) => item.message === "Continue this project");
  assert.equal(request.project_id, firstProjectData.id);
  assert.deepEqual(request.history, [
    { role: "user", content: "First project's saved request" },
    { role: "assistant", content: "First project's saved answer" },
  ]);
});

test("switching projects restores the model and reasoning settings for that chat", async (t) => {
  const { window, projectStore } = await makeRenderer();
  t.after(() => window.close());
  const project = [...projectStore.values()][0];
  project.chat_settings = {
    model: "local::session-model",
    think: true,
    thinking_depth: "extended",
    reflections: false,
    temperature: 0.3,
  };
  const globalSettings = window.localStorage.getItem("infliction.settings");

  assert.equal(await window.eval(`switchProject(${JSON.stringify(project.id)})`), true);

  assert.equal(window.localStorage.getItem("infliction.settings"), globalSettings);
  assert.equal(window.document.querySelector("#setModel").value, "local::session-model");
  assert.equal(window.document.querySelector("#setThink").checked, true);
  assert.equal(window.document.querySelector("#setThinkDepth").value, "extended");
  assert.equal(window.document.querySelector("#setReflect").checked, false);
  assert.equal(window.document.querySelector("#setTemp").value, "0.3");
  assert.equal(window.document.querySelector("#chatModel").textContent, "local::session-model · Sitzung");

  const otherId = await window.eval(`(async () => {
    const response = await api("/api/projects", { method: "POST", body: JSON.stringify({
      name: "Project without session settings", workspace: "C:/infliction-qa",
    }) });
    await loadProjects();
    return response.project.id;
  })()`);
  assert.equal(await window.eval(`switchProject(${JSON.stringify(otherId)})`), true);
  assert.equal(
    window.document.querySelector("#setModel").value,
    JSON.parse(globalSettings).model,
  );
  assert.equal(
    [...window.document.querySelectorAll("#setModel option")]
      .some((option) => option.value === "local::session-model"),
    false,
  );
});

test("project rename and delete controls persist their operations", async (t) => {
  const { window, calls, projectStore } = await makeRenderer();
  t.after(() => window.close());
  const originalProject = [...projectStore.values()].find((project) => project.name === "Erstes Projekt");
  assert.ok(originalProject);

  window.document.querySelector("#projectRenameBtn").click();
  await answerDialog(window, "Renamed QA project");
  await waitFor(() => window.document.querySelector("#projectName").textContent === "Renamed QA project");
  assert.equal(projectStore.get(originalProject.id).name, "Renamed QA project");
  assert.ok(calls.some((call) => call.path === `/api/projects/${originalProject.id}/rename`));

  window.document.querySelector("#projectDeleteBtn").click();
  await answerDialog(window, "");
  await waitFor(() => calls.some((call) => call.path === `/api/projects/${originalProject.id}` && call.method === "DELETE"));
  await waitFor(() => !projectStore.has(originalProject.id));
  await waitFor(() => window.document.querySelector("#projectName").textContent === "Erstes Projekt");
});

test("deleting the active project switches to the remaining one and updates the title", async (t) => {
  const { window, calls, projectStore } = await makeRenderer();
  t.after(() => window.close());
  const firstId = [...projectStore.values()][0].id;
  const createdId = await window.eval(`(async () => {
    const r = await api("/api/projects", { method: "POST", body: JSON.stringify({
      name: "Zweites Projekt", workspace: "C:/infliction-qa",
    }) });
    await loadProjects();
    await switchProject(r.project.id);
    return r.project.id;
  })()`);
  assert.equal(window.document.querySelector("#projectName").textContent, "Zweites Projekt");
  assert.equal(window.document.title, "Infliction - Zweites Projekt");

  window.document.querySelector("#projectDeleteBtn").click();
  await answerDialog(window, "");
  await waitFor(() => !projectStore.has(createdId));
  await waitFor(() => window.document.querySelector("#projectName").textContent === "Erstes Projekt");
  assert.equal(window.document.title, "Infliction - Erstes Projekt");
  assert.ok(calls.some((call) => call.path === `/api/projects/${firstId}/activate` && call.method === "POST"));
});

test("openFile discards a response that arrives after a project switch", async (t) => {
  const { window, calls, projectStore, fileGate } = await makeRenderer();
  t.after(() => window.close());
  const firstId = [...projectStore.values()][0].id;
  const secondId = await window.eval(`(async () => {
    const r = await api("/api/projects", { method: "POST", body: JSON.stringify({
      name: "Zweites Projekt", workspace: "C:/infliction-qa",
    }) });
    await loadProjects();
    await switchProject(r.project.id);
    await switchProject(${JSON.stringify(firstId)});
    return r.project.id;
  })()`);

  fileGate.promise = new Promise((resolve) => { fileGate.resolve = resolve; });
  void window.eval("openFile('a.txt')");
  await waitFor(() => calls.some((call) => call.path === "/api/file" && call.method === "GET"));
  await window.eval(`switchProject(${JSON.stringify(secondId)})`);
  fileGate.resolve();
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert.equal(window.document.querySelectorAll("#tabs .tab").length, 0);
});

test("a failed follow-up activation after deletion keeps the real error status", async (t) => {
  const { window, projectStore } = await makeRenderer();
  t.after(() => window.close());
  const firstId = [...projectStore.values()][0].id;
  const remainingId = await window.eval(`(async () => {
    const r = await api("/api/projects", { method: "POST", body: JSON.stringify({
      name: "Restprojekt", workspace: "C:/infliction-qa",
    }) });
    await loadProjects();
    await switchProject(r.project.id);
    await switchProject(${JSON.stringify(firstId)});
    return r.project.id;
  })()`);
  projectStore.get(remainingId).workspace_exists = false;

  window.document.querySelector("#projectDeleteBtn").click();
  await answerDialog(window, "Ja, löschen");
  await waitFor(() => !projectStore.has(firstId));
  await waitFor(() => window.document.querySelector("#dialogTitle").textContent.includes("Projektordner fehlt"));
  window.document.querySelector("#dialogCancel").click();
  await waitFor(() => window.document.querySelector("#sbMsg").textContent.includes("abgebrochen"));
  assert.equal(window.document.querySelector("#projectName").textContent, "Kein Projekt");
  assert.equal(window.document.querySelectorAll("#projectList .proj-item.active").length, 0);
});

test("provider settings offer only the curated uncensored free chat model", async (t) => {
  const { window, calls, providers } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="settings"]').click();
  assert.equal(window.document.querySelector("#providerModel").value, "cognitivecomputations/dolphin-mistral-24b-venice-edition:free");
  assert.ok(!window.document.querySelector("#providerPreset option[value=gemini]"));
  window.document.querySelector("#providerKey").value = "qa-secret";
  window.document.querySelector("#providerContextWindow").value = "8192";
  window.document.querySelector("#providerSave").click();
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Provider gespeichert: OpenRouter");
  assert.equal(providers.length, 1);
  const saveCall = calls.find((call) => call.path === "/api/providers" && call.method === "POST");
  assert.equal(saveCall.body.api_key, "qa-secret");
  assert.equal(saveCall.body.context_window, 8192);
  assert.equal(window.document.querySelector("#providerKey").value, "");

  window.document.querySelector("#providerFetchModels").click();
  await waitFor(() => window.document.querySelector("#sbMsg").textContent.startsWith("1 geprüfte uncensored/free Modelle geladen"));
  assert.deepEqual(
    [...window.document.querySelectorAll("#providerModelOptions option")].map((option) => option.value),
    ["cognitivecomputations/dolphin-mistral-24b-venice-edition:free"],
  );

  const enabled = window.document.querySelector("#providerList input[type=checkbox]");
  enabled.checked = false;
  enabled.dispatchEvent(new window.Event("change"));
  await waitFor(() => calls.some((call) => call.path === "/api/providers/openrouter/enabled"));
  assert.equal(providers[0].enabled, false);

  window.document.querySelector("#providerList button").click();
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Provider entfernt: OpenRouter");
  assert.equal(providers.length, 0);
});

test("settings can create, inspect, and confirm removal of workspace Python environments", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="settings"]').click();
  await waitFor(() => window.document.querySelector("#environmentList .local-model-item"));

  const firstRow = window.document.querySelector("#environmentList .local-model-item");
  assert.match(firstRow.textContent, /\.venv/);
  firstRow.querySelectorAll("button")[1].click();
  await waitFor(() => !window.document.querySelector("#environmentDetails").hidden);
  assert.match(window.document.querySelector("#environmentDetails").textContent, /home = C:\/Python/);

  window.document.querySelector("#environmentList .local-model-item button").click();
  await waitFor(() => calls.some((call) => call.path === "/api/environments"
    && call.body.action === "venv_activate"));
  await waitFor(() => window.document.querySelector("#environmentList .local-model-item").textContent.includes("Standard"));

  window.document.querySelector("#environmentPath").value = "qa-venv";
  window.document.querySelector("#environmentCreate").click();
  await waitFor(() => calls.some((call) => call.path === "/api/environments"
    && call.method === "POST" && call.body.action === "venv_create"));
  await waitFor(() => window.document.querySelectorAll("#environmentList .local-model-item").length === 2);

  const remove = window.document.querySelector("#environmentList .local-model-item button:last-child");
  remove.click();
  await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden"));
  assert.equal(calls.some((call) => call.path === "/api/environments"
    && call.body.action === "venv_remove"), false);
  window.document.querySelector("#dialogConfirm").click();
  await waitFor(() => calls.some((call) => call.path === "/api/environments"
    && call.body.action === "venv_remove"));
});

test("unapproved legacy providers are not reported as active uncensored fallbacks", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [{
    id: "legacy", name: "Legacy provider", model: "vendor/model:free",
    enabled: true, uncensored: false,
  }]);
  t.after(() => window.close());
  await waitFor(() => window.document.querySelector("#providerList .provider-item"));

  assert.notEqual(window.document.querySelector("#ollamaText").textContent, "API-Provider bereit · Fallback aktiviert");
  assert.equal(window.document.querySelector("#ollamaStatus").classList.contains("ok"), false);
  const enabled = window.document.querySelector("#providerList input[type=checkbox]");
  assert.equal(enabled.checked, false);
  assert.equal(enabled.disabled, true);
});

test("clearing chat history blocks sends until empty history is persisted", async (t) => {
  const { window, calls, chatRequests, historyClearGate } = await makeRenderer();
  t.after(() => window.close());
  const input = window.document.querySelector("#input");
  const send = async (message) => {
    input.value = message;
    window.document.querySelector("#btnSend").click();
    await waitFor(() => chatRequests.some((request) => request.message === message));
    await waitFor(() => !window.document.querySelector("#btnSend").disabled);
  };

  await send("This should be forgotten");
  let releaseClear;
  historyClearGate.promise = new Promise((resolve) => { releaseClear = resolve; });
  window.document.querySelector("#chatClear").click();
  await waitFor(() => calls.some((call) => call.path.endsWith("/messages") && call.method === "POST"));
  assert.equal(window.document.querySelector("#btnSend").disabled, true);
  input.value = "Attempt during clear";
  window.document.querySelector("#btnSend").click();
  assert.equal(chatRequests.length, 1);
  releaseClear();
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Chatverlauf gelöscht.");
  const clearCall = calls.findLast((call) => call.path.endsWith("/messages"));
  assert.deepEqual(clearCall.body, []);
  assert.ok(calls.some((call) => call.path.endsWith("/run-events") && call.method === "DELETE"));
  assert.match(window.document.querySelector("#messages").textContent, /Neuer Chat/);

  await send("Start a clean conversation");
  const nextRequest = chatRequests.find((request) => request.message === "Start a clean conversation");
  assert.deepEqual(nextRequest.history, []);
});


test("chat attaches a local image and sends its bytes to the chat API", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());
  window.FileReader = class {
    readAsDataURL(file) {
      this.result = `data:${file.type};base64,iVBORw0KGgoeHh4=`;
      this.onload();
    }
  };
  const picker = window.document.querySelector("#imagePicker");
  Object.defineProperty(picker, "files", { configurable: true, value: [{ name: "screen.png", type: "image/png", size: 16 }] });
  picker.dispatchEvent(new window.Event("change"));
  assert.equal(window.document.querySelector("#imageAttachment").classList.contains("hidden"), false);
  window.document.querySelector("#input").value = "Describe this screenshot";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.deepEqual(chatRequests[0].images, [{ mime_type: "image/png", data: "iVBORw0KGgoeHh4=" }]);
  assert.match(window.document.querySelector("#messages").textContent, /Describe this screenshot/);
});

test("quick open finds files outside the lazily loaded explorer tree", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());

  window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "p", ctrlKey: true, bubbles: true }));
  await waitFor(() => calls.some((call) => call.path === "/api/tree/all"));
  await waitFor(() => [...window.document.querySelectorAll(".qo-item")]
    .some((item) => item.textContent.includes("hidden.md")));

  const input = window.document.querySelector("#qoInput");
  input.value = "hidden";
  input.dispatchEvent(new window.Event("input", { bubbles: true }));
  assert.ok([...window.document.querySelectorAll(".qo-item")]
    .some((item) => item.textContent.includes("docs/deep/hidden.md")));
});

test("saved llama.cpp context stays visible and is sent before runtime status is available", async (t) => {
  const { window, chatRequests } = await makeRenderer(
    "http://127.0.0.1:8377/", [], { model: "llama.cpp::local-model", num_ctx: 8192 },
  );
  t.after(() => window.close());
  assert.equal(window.document.querySelector("#setCtx").value, "8192");
  window.document.querySelector("#input").value = "Hallo";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.equal(chatRequests[0].model, "llama.cpp::local-model");
  assert.equal(chatRequests[0].num_ctx, 8192);
});

test("invalid stored context sizes fall back to a selectable option", async (t) => {
  const { window, chatRequests } = await makeRenderer(
    "http://127.0.0.1:8377/", [], { num_ctx: 8192 },
  );
  t.after(() => window.close());

  assert.equal(window.document.querySelector("#setCtx").value, "32768");
  window.document.querySelector("#input").value = "Check the context size";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.equal(chatRequests[0].num_ctx, 32768);
});

test("a failed provider toggle rolls the checkbox back", async (t) => {
  const { window } = await makeRenderer("http://127.0.0.1:8377/", [{
    id: "failing", name: "Failing", model: "test-model",
    enabled: false, uncensored: true,
  }]);
  t.after(() => window.close());

  await waitFor(() => window.document.querySelector("#providerList .provider-item input[type=checkbox]"));
  const checkbox = window.document.querySelector("#providerList .provider-item input[type=checkbox]");
  checkbox.checked = true;
  checkbox.dispatchEvent(new window.Event("change", { bubbles: true }));
  await waitFor(() => checkbox.checked === false);
  assert.match(window.document.querySelector("#sbMsg").textContent, /Provider-Einstellung fehlgeschlagen/);
});

test("a failed health request clears the placeholder workspace path", async (t) => {
  const { window, healthGate } = await makeRenderer();
  t.after(() => window.close());
  healthGate.fail = true;

  await window.eval("loadSettings()");

  await waitFor(() => window.document.querySelector("#wsPath").textContent === "");
  assert.equal(window.document.querySelector("#wsPath").title, "");
  assert.equal(window.document.querySelector("#ollamaStatus").classList.contains("bad"), true);
});

test("stopping a stream keeps the partial answer and reports Abgebrochen", async (t) => {
  const { window, chatRequests, chatStreamGate, calls } = await makeRenderer();
  t.after(() => window.close());
  chatStreamGate.promise = new Promise((resolve) => { chatStreamGate.resolve = resolve; });

  window.document.querySelector("#input").value = "Abort after partial output";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  await waitFor(() => window.document.querySelector("#messages").textContent.includes("Partial answer"));

  window.document.querySelector("#btnStop").click();
  await waitFor(() => !window.document.querySelector("#btnSend").disabled);
  assert.ok(calls.some((call) => call.path === "/api/chat/cancel"));
  assert.equal(window.document.querySelector("#sbMsg").textContent, "Abgebrochen");
  assert.match(window.document.querySelector("#messages").textContent, /Partial answer/);
});

test("slash autocomplete lists commands and inserts the selection", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  await waitFor(() => calls.some((call) => call.path === "/api/commands"));

  const input = window.document.querySelector("#input");
  const menu = window.document.querySelector("#slashMenu");
  input.value = "/rev";
  input.dispatchEvent(new window.Event("input", { bubbles: true }));

  assert.equal(menu.classList.contains("hidden"), false);
  assert.match(menu.textContent, /review/);
  assert.doesNotMatch(menu.textContent, /rea-triage/);

  input.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Tab", bubbles: true }));
  assert.equal(input.value, "/review ");
  assert.equal(menu.classList.contains("hidden"), true);
});

test("model metrics show the context usage in the status bar", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector("#input").value = "Explain the change";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => !window.document.querySelector("#btnSend").disabled);
  await waitFor(() => window.document.querySelector("#messages").textContent.includes("Final answer"));

  assert.equal(window.document.querySelector("#sbCtx").textContent, "Kontext 15% (1200/8192)");
});

test("a message during a busy stream is queued as steering", async (t) => {
  const { window, calls, chatRequests, chatStreamGate } = await makeRenderer();
  t.after(() => window.close());
  chatStreamGate.promise = new Promise((resolve) => { chatStreamGate.resolve = resolve; });

  window.document.querySelector("#input").value = "Abort after partial output";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  await waitFor(() => window.document.querySelector("#messages").textContent.includes("Partial answer"));

  window.document.querySelector("#input").value = "Bitte kurz fassen";
  await window.eval("sendMessage()");
  await waitFor(() => calls.some((call) => call.path === "/api/chat/steer"));
  const steer = calls.find((call) => call.path === "/api/chat/steer");
  assert.equal(steer.body.message, "Bitte kurz fassen");
  assert.equal(chatRequests.length, 1);

  window.document.querySelector("#btnStop").click();
  await waitFor(() => !window.document.querySelector("#btnSend").disabled);
});

test("switching the workspace keeps the chat history visible", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector("#input").value = "Keep this conversation";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => window.document.querySelector("#messages").textContent.includes("Final answer"));

  const drive = [...window.document.querySelectorAll("#driveBar .drive")]
    .find((button) => button.textContent === "D");
  drive.click();
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Workspace: D:/");

  assert.match(window.document.querySelector("#messages").textContent, /Final answer/);
});

test("clearing chat history is blocked during a workspace transition", async (t) => {
  const { window, calls, workspaceGate } = await makeRenderer();
  t.after(() => window.close());
  let releaseWorkspace;
  workspaceGate.promise = new Promise((resolve) => { releaseWorkspace = resolve; });

  const drive = [...window.document.querySelectorAll("#driveBar .drive")]
    .find((button) => button.textContent === "D");
  drive.click();
  await waitFor(() => calls.some((call) => call.path === "/api/workspace"));

  window.document.querySelector("#chatClear").click();
  assert.equal(window.document.querySelector("#sbMsg").textContent, "Zum Löschen zuerst den Agenten stoppen.");

  releaseWorkspace();
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Workspace: D:/");
});

test("offline model setting is persisted and sent with chat requests", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());
  const setting = window.document.querySelector("#setOfflineInference");
  setting.click();
  assert.equal(JSON.parse(window.localStorage.getItem("infliction.settings")).offlineInference, true);
  window.document.querySelector("#input").value = "Hallo";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.equal(chatRequests[0].offline_inference, true);
});

test("chat allows image-only prompts and clears a removed image", async (t) => {
  const { window, chatRequests } = await makeRenderer();
  t.after(() => window.close());
  window.FileReader = class {
    readAsDataURL(file) { this.result = `data:${file.type};base64,iVBORw0KGgoeHh4=`; this.onload(); }
  };
  const picker = window.document.querySelector("#imagePicker");
  Object.defineProperty(picker, "files", { configurable: true, value: [{ name: "x.png", type: "image/png", size: 16 }] });
  picker.dispatchEvent(new window.Event("change"));
  window.document.querySelector("#imageRemove").click();
  assert.equal(window.document.querySelector("#imageAttachment").classList.contains("hidden"), true);
  Object.defineProperty(picker, "files", { configurable: true, value: [{ name: "x.png", type: "image/png", size: 16 }] });
  picker.dispatchEvent(new window.Event("change"));
  window.document.querySelector("#btnSend").click();
  await waitFor(() => chatRequests.length === 1);
  assert.equal(chatRequests[0].message, "Analysiere das angehängte Bild.");
  assert.equal(chatRequests[0].images.length, 1);
});

test("Monaco's one-slash URI serialization still saves edits and disposes models", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  const disposed = [];
  const models = new Map();
  // Wie echtes Monaco: infliction:///src/edits.js -> infliction:/src/edits.js
  const parse = (value) => {
    const match = /^([a-z][a-z0-9+.-]*):\/\/(.*)$/i.exec(value);
    const serialized = match ? `${match[1]}:/${match[2].replace(/^\/+/, "")}` : value;
    return { toString: () => serialized };
  };
  window.monaco = {
    Uri: { parse },
    editor: {
      create: () => ({
        setModel: () => {}, restoreViewState: () => {}, focus: () => {},
        onDidChangeCursorPosition: () => {},
      }),
      getModels: () => [...models.values()],
      getModel: (uri) => models.get(uri.toString()),
      createModel: (value, _language, uri) => {
        let current = value;
        const listeners = [];
        const model = {
          uri,
          getValue: () => current,
          setValue: (next) => { current = next; listeners.forEach((fn) => fn()); },
          onDidChangeContent: (fn) => listeners.push(fn),
          dispose: () => { models.delete(uri.toString()); disposed.push(uri.toString()); },
        };
        models.set(uri.toString(), model);
        return model;
      },
    },
  };

  await window.eval("openFile('src/edits.js')");
  await waitFor(() => models.has("infliction:/src/edits.js"));
  const model = models.get("infliction:/src/edits.js");
  model.setValue("let edited = true;\n");
  await waitFor(() => window.document.querySelector('.tab[title="src/edits.js"].dirty'));

  await window.eval("saveActive()");
  const save = calls.findLast((call) => call.path === "/api/file" && call.method === "POST");
  assert.equal(save?.body.path, "src/edits.js");
  assert.equal(save?.body.content, "let edited = true;\n");

  await window.eval("closeTab('src/edits.js', true)");
  assert.deepEqual(disposed, ["infliction:/src/edits.js"]);
  assert.equal(models.size, 0);
});

test("lab params JSON cannot override the token, action, PID or opt-ins", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="lab"]').click();
  window.document.querySelector("#labPid").value = "4242";
  window.document.querySelector("#labOpen").click();
  await waitFor(() => window.document.querySelector("#labToken").textContent.includes("lab-test-token"));

  window.document.querySelector("#labAction").value = "read";
  window.document.querySelector("#labAddress").value = "0x5000";
  window.document.querySelector("#labParams").value = JSON.stringify({
    address: "0x6000", size: 8,
  }) .replace("}", ',"token":"evil","action":"open","pid":99,'
    + '"allow_kernel":true,"allow_inject":true,"allow_write":true,'
    + '"__proto__":{"polluted":true}}');
  window.document.querySelector("#labRun").click();
  await waitFor(() => calls.some((call) => call.path === "/api/lab/control"
    && call.body.action === "read" && call.body.address === "0x6000"));
  const run = calls.findLast((call) => call.path === "/api/lab/control" && call.body.action === "read");
  assert.equal(run.body.size, 8);
  assert.equal(run.body.token, "lab-test-token");
  assert.equal(run.body.pid, undefined);
  for (const key of ["allow_kernel", "allow_inject", "allow_write", "__proto__"]) {
    assert.equal(Object.hasOwn(run.body, key), false);
  }
});

test("lab pointer_map sends depth as an allowed top-level field", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="lab"]').click();
  window.document.querySelector("#labPid").value = "4242";
  window.document.querySelector("#labOpen").click();
  await waitFor(() => window.document.querySelector("#labToken").textContent.includes("lab-test-token"));

  window.document.querySelector("#labAction").value = "pointer_map";
  window.document.querySelector("#labAddress").value = "0x1000";
  window.document.querySelector("#labSize").value = "5";
  window.document.querySelector("#labRun").click();
  await waitFor(() => calls.some((call) => call.path === "/api/lab/control"
    && call.body.action === "pointer_map"));
  const run = calls.findLast((call) => call.path === "/api/lab/control"
    && call.body.action === "pointer_map");
  assert.equal(run.body.depth, 5);
  assert.equal(run.body.address, "0x1000");
});

test("lab notes_clear maps the search field to the clear target", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="lab"]').click();
  window.document.querySelector("#labPid").value = "4242";
  window.document.querySelector("#labOpen").click();
  await waitFor(() => window.document.querySelector("#labToken").textContent.includes("lab-test-token"));

  window.document.querySelector("#labAction").value = "notes_clear";
  window.document.querySelector("#labQuery").value = "treffer";
  window.document.querySelector("#labRun").click();
  await waitFor(() => calls.some((call) => call.path === "/api/lab/control"
    && call.body.action === "notes_clear"));
  const run = calls.findLast((call) => call.path === "/api/lab/control"
    && call.body.action === "notes_clear");
  assert.equal(run.body.target, "treffer");
  assert.equal(Object.hasOwn(run.body, "query"), false);
});

test("lab session open forwards the Lua opt-in", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="lab"]').click();
  window.document.querySelector("#labPid").value = "4242";
  window.document.querySelector("#labLua").checked = true;
  window.document.querySelector("#labOpen").click();
  await waitFor(() => window.document.querySelector("#labToken").textContent.includes("lab-test-token"));

  const openCall = calls.find((call) => call.path === "/api/lab/control"
    && call.body.action === "open");
  assert.equal(openCall.body.allow_lua, true);
});

test("lab events reset the cursor when the stream changes with no rows", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  let streamId = "stream-a";
  const originalFetch = window.fetch;
  window.fetch = async (url, options = {}) => {
    const parsed = new URL(url, window.location.href);
    if (parsed.pathname === "/api/lab/events") {
      calls.push({ path: parsed.pathname, query: Object.fromEntries(parsed.searchParams), method: "GET", body: {} });
      return ok({
        stream_id: streamId,
        events: streamId === "stream-a"
          ? [{ seq: 5, event: "lab_mutation", kind: "write" }]
          : [],
      });
    }
    return originalFetch(url, options);
  };

  // Erster Poll: stream-a setzt den Cursor auf 5.
  window.eval("pollLabEvents()");
  await waitFor(() => window.document.querySelector("#labEvents").textContent.includes("#5"));
  assert.equal(calls.at(-1).query.since, "0");

  // Streamwechsel mit leerer Antwort muss den Cursor zuruecksetzen.
  const beforeSwitch = calls.length;
  streamId = "stream-b";
  window.eval("pollLabEvents()");
  await waitFor(() => calls.length > beforeSwitch);
  assert.equal(calls.at(-1).query.since, "5");
  await waitFor(() => window.document.querySelector("#labEvents").textContent.trim() === "");

  // Nach dem Reset geht die naechste Anfrage wieder mit since=0 raus.
  window.eval("pollLabEvents()");
  await waitFor(() => calls.at(-1).query.since === "0");
});

test("titlebar and shell use one shared height variable", () => {
  assert.match(cssSource, /--tb-h:\s*\d+px/);
  const blocks = [...cssSource.matchAll(/#titlebar\s*\{([^}]*)\}/g)].map((m) => m[1]);
  assert.ok(blocks.length > 0, "#titlebar-Regel fehlt");
  for (const block of blocks) {
    const height = block.match(/height:\s*([^;]+);/);
    assert.ok(height, "#titlebar ohne Hoehe");
    assert.match(height[1], /var\(--tb-h\)/);
  }
  assert.match(cssSource, /#shell\s*\{[^}]*height:\s*calc\(100vh - var\(--tb-h\)\)/);
});

test("titlebar groups project actions and keeps destructive actions visually separate", (t) => {
  const dom = new Window();
  t.after(() => dom.close());
  const titlebar = dom.document;
  titlebar.write(htmlSource);
  const groups = [...titlebar.querySelectorAll("#titlebar .menubar-group")];
  assert.deepEqual(groups.map((group) => group.dataset.toolbarGroup), ["project", "editor", "agent"]);
  assert.deepEqual([...groups[0].querySelectorAll("[data-act]")].map((button) => button.dataset.act), ["openFolder", "newFile", "newFolder"]);
  assert.deepEqual([...groups[1].querySelectorAll("[data-act]")].map((button) => button.dataset.act), ["save", "delete"]);
  assert.deepEqual([...groups[2].querySelectorAll("[data-act]")].map((button) => button.dataset.act), ["selfReview"]);
  assert.equal(groups[2].querySelector("#chatToggle")?.closest(".menubar-group"), groups[2]);
  assert.ok(titlebar.querySelector("#titlebar .brand-mark[aria-hidden='true'] svg"));
  assert.match(cssSource, /\.menubar-group\s*\{[^}]*display:\s*flex/s);
});

test("empty-workspace branding uses the custom gothic mark instead of a stock glyph", (t) => {
  const dom = new Window();
  t.after(() => dom.close());
  dom.document.write(htmlSource);
  const mark = dom.document.querySelector("#welcome .w-mark[aria-hidden='true'] svg");
  assert.ok(mark);
  assert.equal(dom.document.querySelector("#welcome .w-mark").textContent.trim(), "");
});

test("model-supplied tool names and counts are escaped in the trace summary", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector("#input").value = "XSS tool name";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => window.document.querySelector("#traceBody .tr-verdict"));
  await waitFor(() => !window.document.querySelector("#btnSend").disabled);

  const verdict = window.document.querySelector("#traceBody .tr-verdict").textContent;
  assert.match(verdict, /Zusammenfassung/);
  assert.ok(verdict.includes('<img src=x onerror=alert(1)>'));
  assert.equal(window.document.querySelector("#traceBody img"), null);
  const saved = [...window.document.querySelectorAll("#traceBody .tr-note")]
    .map((node) => node.textContent).join(" ");
  assert.ok(saved.includes("<script>alert(2)</script>"));
  assert.equal(window.document.querySelector("#traceBody script"), null);
});

test("malformed NDJSON lines are reported and the final chunk is parsed", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector("#input").value = "Malformed NDJSON";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => window.document.querySelector("#messages").textContent.includes("Letzter Satz"));
  assert.match(window.document.querySelector("#traceBody").textContent, /kein gueltiges JSON/);
});

test("a corrupt project index is reported and never auto-created", async (t) => {
  const { window, calls } = await makeRenderer("http://127.0.0.1:8377/", [], null, true);
  t.after(() => window.close());
  assert.match(window.document.querySelector("#sbMsg").textContent, /Projektindex beschädigt/);
  assert.equal(calls.some((call) => call.path === "/api/projects" && call.method === "POST"), false);
  window.document.querySelector("#projectNew").click();
  assert.equal(calls.some((call) => call.path === "/api/projects" && call.method === "POST"), false);
});

test("provider model lookup keeps the raw ID for the API request", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-panel="settings"]').click();
  window.document.querySelector("#providerId").value = "OpenRouter";
  window.document.querySelector("#providerFetchModels").click();
  await waitFor(() => calls.some((call) => call.path === "/api/providers/OpenRouter/models"));
  await waitFor(() => /geprüfte uncensored\/free Modelle geladen/.test(
    window.document.querySelector("#sbMsg").textContent));
});

test("activity bar reveals a collapsed sidebar when switching panels", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const sidebar = window.document.querySelector("#sidebar");
  sidebar.classList.add("collapsed");
  window.document.querySelector('.act[data-panel="search"]').click();
  assert.ok(!sidebar.classList.contains("collapsed"));
  assert.ok(window.document.querySelector("#panel-search").classList.contains("active"));
});

test("modal dialogs return focus to the invoking control", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  // renameProject setzt danach nur Status/Projektliste, kein anderes Control
  // zieht den Fokus weiter (wie z. B. activateTab nach newFile).
  const invoker = window.document.querySelector("#projectRenameBtn");
  invoker.focus();
  assert.equal(window.document.activeElement, invoker);

  invoker.click();
  await answerDialog(window, "Fokus-Projekt");
  await waitFor(() => window.document.activeElement === invoker);

  invoker.focus();
  invoker.click();
  await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden"));
  window.document.querySelector("#dialogCancel").click();
  await waitFor(() => window.document.activeElement === invoker);
});

test("MCP elicitation asks through a reviewed form and submits the user's explicit choice", async (t) => {
  const { window, elicitationGate } = await makeRenderer(
    "http://127.0.0.1:8377/", [], null, false,
    "window.__elicitationTest = { poll: pollMcpElicitation, busy: () => mcpElicitationBusy };",
  );
  t.after(() => window.close());
  elicitationGate.request = {
    id: "a".repeat(32), server: "Documentation MCP", message: "Which version should I search?",
    schema: { type: "object", properties: {
      version: { type: "string", title: "Version", enum: ["stable", "preview"], description: "Choose a track." },
    }, required: ["version"] },
  };
  await waitFor(() => !window.__elicitationTest.busy());
  void window.__elicitationTest.poll();
  await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden"));
  assert.match(window.document.querySelector("#dialogTitle").textContent, /Documentation MCP/);
  assert.equal(window.document.querySelector("#dialogFields select").options.length, 2);
  const select = window.document.querySelector("#dialogFields select");
  select.value = "preview";
  window.document.querySelector("#dialogConfirm").click();
  await waitFor(() => elicitationGate.decisions.length === 1);
  assert.deepEqual(elicitationGate.decisions[0].response, {
    action: "accept", content: { version: "preview" },
  });
});

test("MCP elicitation can be declined without sending form values", async (t) => {
  const { window, elicitationGate } = await makeRenderer(
    "http://127.0.0.1:8377/", [], null, false,
    "window.__elicitationTest = { poll: pollMcpElicitation, busy: () => mcpElicitationBusy };",
  );
  t.after(() => window.close());
  elicitationGate.request = {
    id: "b".repeat(32), server: "Unknown MCP", message: "Provide a choice",
    schema: { type: "object", properties: { choice: { type: "string" } } },
  };
  await waitFor(() => !window.__elicitationTest.busy());
  void window.__elicitationTest.poll();
  await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden"));
  window.document.querySelector("#dialogDecline").click();
  await waitFor(() => elicitationGate.decisions.length === 1);
  assert.deepEqual(elicitationGate.decisions[0].response, { action: "decline" });
});

test("MCP URL elicitation shows the destination and opens it only after explicit consent", async (t) => {
  const { window, elicitationGate } = await makeRenderer(
    "http://127.0.0.1:8377/", [], null, false,
    "window.__elicitationTest = { poll: pollMcpElicitation, busy: () => mcpElicitationBusy };",
  );
  t.after(() => window.close());
  const opened = [];
  window.infliction.openExternal = async (url) => opened.push(url);
  elicitationGate.request = {
    id: "c".repeat(32), server: "Identity MCP", mode: "url", url: "https://login.example.org/authorize",
    message: "Authorize this provider",
  };
  await waitFor(() => !window.__elicitationTest.busy());
  void window.__elicitationTest.poll();
  await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden"));
  assert.equal(window.document.querySelector("#dialogUrl strong").textContent, "login.example.org");
  assert.equal(window.document.querySelector("#dialogUrl code").textContent, "https://login.example.org/authorize");
  assert.deepEqual(opened, []);
  window.document.querySelector("#dialogConfirm").click();
  await waitFor(() => elicitationGate.decisions.length === 1);
  assert.deepEqual(opened, ["https://login.example.org/authorize"]);
  assert.deepEqual(elicitationGate.decisions[0].response, { action: "accept" });
});

test("modal dialogs trap tab focus inside the overlay", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-act="newFile"]').click();
  await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden"));
  const input = window.document.querySelector("#dialogInput");
  const confirm = window.document.querySelector("#dialogConfirm");
  const tab = (target, shift = false) => target.dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "Tab", bubbles: true, cancelable: true, shiftKey: shift,
  }));

  // jsdom bewegt den Fokus nicht nativ bei Tab; geprueft werden die Raender
  // der Falle und der Einstieg von aussen.
  confirm.focus();
  tab(confirm);
  assert.equal(window.document.activeElement?.id, "dialogInput");
  tab(input, true);
  assert.equal(window.document.activeElement?.id, "dialogConfirm");
  window.document.querySelector('[data-act="refresh"]').focus();
  tab(window.document.querySelector('[data-act="refresh"]'));
  assert.equal(window.document.activeElement?.id, "dialogInput");
});

test("overlapping dialogs are queued instead of overwriting each other", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  window.document.querySelector('[data-act="newFile"]').click();
  window.document.querySelector('[data-act="newFolder"]').click();

  await answerDialog(window, "src/queued.py");
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Erstellt: src/queued.py");
  await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden")
    && window.document.querySelector("#dialogTitle").textContent === "Neuer Ordner");
  await answerDialog(window, "src/queued_dir");
  await waitFor(() => window.document.querySelector("#sbMsg").textContent
    === "Ordner erstellt: src/queued_dir");

  assert.ok(calls.some((call) => call.path === "/api/create"
    && call.method === "POST" && call.body.type === "file" && call.body.path === "src/queued.py"));
  assert.ok(calls.some((call) => call.path === "/api/create"
    && call.method === "POST" && call.body.type === "dir" && call.body.path === "src/queued_dir"));
});

test("keyboard shortcuts stay inert while an overlay owns the keyboard", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  await window.eval("openFile('src/guard.py')");
  await waitFor(() => window.document.querySelector('.tab[title="src/guard.py"]'));

  window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "p", ctrlKey: true, bubbles: true }));
  assert.equal(window.document.querySelector("#quickOpen").classList.contains("hidden"), false);
  const before = calls.filter((call) => call.path === "/api/file" && call.method === "POST").length;
  window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "s", ctrlKey: true, bubbles: true }));
  window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "b", ctrlKey: true, bubbles: true }));
  assert.equal(calls.filter((call) => call.path === "/api/file" && call.method === "POST").length, before);
  assert.equal(window.document.querySelector("#sidebar").classList.contains("collapsed"), false);

  window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  assert.equal(window.document.querySelector("#quickOpen").classList.contains("hidden"), true);
  window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "b", ctrlKey: true, bubbles: true }));
  assert.equal(window.document.querySelector("#sidebar").classList.contains("collapsed"), true);
});

test("ctrl+s saves while an editable target owns the keyboard", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  await window.eval("openFile('src/save.py')");
  await waitFor(() => window.document.querySelector('.tab[title="src/save.py"]'));

  const area = window.document.createElement("textarea");
  window.document.body.appendChild(area);
  area.dispatchEvent(new window.KeyboardEvent("keydown", { key: "s", ctrlKey: true, bubbles: true }));
  await waitFor(() => calls.some((call) => call.path === "/api/file"
    && call.method === "POST" && call.body.path === "src/save.py"));
  await waitFor(() => window.document.querySelector("#sbMsg").textContent === "Gespeichert: save.py");

  // Nur der Speichern-Shortcut ist in Eingabefeldern erlaubt.
  area.dispatchEvent(new window.KeyboardEvent("keydown", { key: "b", ctrlKey: true, bubbles: true }));
  assert.equal(window.document.querySelector("#sidebar").classList.contains("collapsed"), false);
  area.remove();
});

test("ui_action open_panel switches the active activity button and panel", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  assert.equal(window.document.querySelector(".act.active").dataset.panel, "explorer");

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "open_panel", args: { panel: "browser" },
  })})`);
  assert.equal(window.document.querySelector(".act.active").dataset.panel, "browser");
  assert.equal(window.document.querySelector(".panel.active").id, "panel-browser");

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "open_panel", args: { panel: "knowledge" },
  })})`);
  assert.equal(window.document.querySelector(".act.active").dataset.panel, "knowledge");
  assert.equal(window.document.querySelector(".panel.active").id, "panel-knowledge");
});

test("ui_action open_file opens a tab and reveals a line when requested", async (t) => {
  const { window, calls, editorCalls } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "open_file", args: { path: "src/ui.py" },
  })})`);
  assert.ok(window.document.querySelector('.tab[title="src/ui.py"]'));
  assert.ok(calls.some((call) => call.path === "/api/file"
    && call.method === "GET" && call.query.path === "src/ui.py"));
  assert.equal(editorCalls.length, 0);

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "open_file", args: { path: "src/ui.py", line: 7, column: 8 },
  })})`);
  assert.ok(editorCalls.some((call) => call.type === "reveal" && call.line === 7));
  assert.ok(editorCalls.some((call) => call.type === "position"
    && call.position.lineNumber === 7 && call.position.column === 8));
});

test("ui_action open_file does not reveal a line in the wrong file after context switch", async (t) => {
  const { window, editorCalls, fileGate } = await makeRenderer();
  t.after(() => window.close());
  await window.eval("openFile('src/current.py')");
  await waitFor(() => window.document.querySelector('.tab[title="src/current.py"]'));
  editorCalls.length = 0;

  // openFile wartet auf /api/file; waehrenddessen wechselt der Kontext.
  fileGate.promise = new Promise((resolve) => { fileGate.resolve = resolve; });
  await window.eval(`
    void (window.__openPromise = handleUiAction(${JSON.stringify({
      type: "ui_action", action: "open_file", args: { path: "src/other.py", line: 7 },
    })}));
  `);
  await waitFor(() => fileGate.promise);
  await window.eval("closeAllTabs();");
  fileGate.resolve();
  await window.eval("window.__openPromise;");
  const wrong = editorCalls.filter((call) =>
    (call.type === "reveal" || call.type === "position") && call.line === 7);
  assert.deepEqual(wrong, []);
});

test("ui_action show_self_review renders backend findings without a new API call", async (t) => {
  const { window, selfReviewRequests } = await makeRenderer();
  t.after(() => window.close());
  const claim = 'eval(user) <img src=x onerror="alert(1)">';
  const payload = {
    ok: true,
    own_source: true,
    files: ["src/app.py"],
    findings: [{
      file: "src/app.py", line: 3, claim, fix: "Parser verwenden",
      category: "defense", evidence: "eval(user)", verified_at: "src/app.py:3",
    }],
    rejected: [],
    counts: { files: 1, findings: 1, rejected: 0 },
  };

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "show_self_review", args: { payload, own: true },
  })})`);
  assert.equal(window.document.querySelector(".panel.active").id, "panel-selfreview");
  assert.equal(selfReviewRequests.length, 0);
  const results = window.document.querySelector("#srResults");
  assert.match(results.textContent, /src\/app\.py:3/);
  assert.ok(results.textContent.includes(claim));
  assert.equal(results.querySelector("img"), null);
  assert.match(window.document.querySelector("#sbMsg").textContent, /1 verifizierte Befunde/);
});

test("ui_action project_switch activates the requested project", async (t) => {
  const { window, calls, projectStore } = await makeRenderer();
  t.after(() => window.close());
  const original = [...projectStore.values()][0];

  window.document.querySelector("#projectNew").click();
  await answerDialog(window, "Second UI project");
  await waitFor(() => window.document.querySelector("#projectName").textContent === "Second UI project");

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "project_switch", args: { project_id: original.id },
  })})`);
  await waitFor(() => window.document.querySelector("#projectName").textContent === original.name);
  assert.ok(calls.some((call) => call.path === `/api/projects/${original.id}/activate`
    && call.method === "POST"));
});

test("ui_action project_deleted follows the backend's newly active project", async (t) => {
  const { window, calls, projectStore } = await makeRenderer();
  t.after(() => window.close());
  const first = [...projectStore.values()][0];

  window.document.querySelector("#projectNew").click();
  await answerDialog(window, "Second UI project");
  await waitFor(() => window.document.querySelector("#projectName").textContent === "Second UI project");
  const second = [...projectStore.values()].find((p) => p.name === "Second UI project");

  // Das Backend loescht das aktive Projekt und aktiviert das verbleibende,
  // bevor es das ui_action an den Renderer schickt (Runde 21).
  await window.eval(`api("/api/projects/${second.id}", { method: "DELETE" })`);
  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "project_deleted", args: { project_id: second.id },
  })})`);

  await waitFor(() => window.document.querySelector("#projectName").textContent === first.name);
  assert.equal(window.document.title, `Infliction - ${first.name}`);
  assert.ok(calls.some((call) => call.path === `/api/projects/${first.id}/activate`
    && call.method === "POST"));
});

test("ui_action ignores unknown actions without touching the UI or backend", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());
  const callsBefore = calls.length;
  const panelBefore = window.document.querySelector(".panel.active").id;
  const statusBefore = window.document.querySelector("#sbMsg").textContent;

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: '<img src=x onerror="alert(1)">', args: { panel: "settings" },
  })})`);
  assert.equal(calls.length, callsBefore);
  assert.equal(window.document.querySelector(".panel.active").id, panelBefore);
  assert.equal(window.document.querySelector("#sbMsg").textContent, statusBefore);
  assert.equal(window.document.querySelector("#traceBody img"), null);
  assert.match(window.document.querySelector("#traceBody").textContent, /Unbekannte UI-Aktion ignoriert/);
});

test("ui_action set_status renders HTML-like text as text", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const text = '<img src=x onerror="alert(1)"> Status';

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "set_status", args: { text },
  })})`);
  const status = window.document.querySelector("#sbMsg");
  assert.equal(status.textContent, text);
  assert.equal(status.querySelector("img"), null);
});

test("runBrowserControl posts to the browser endpoint and renders results as text", async (t) => {
  const { window, calls, browserRequests } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`runBrowserControl(${JSON.stringify({
    action: "navigate", url: "https://example.test/", seconds: 2,
  })})`);
  await waitFor(() => browserRequests.length === 1);
  assert.deepEqual(browserRequests[0], {
    action: "navigate", url: "https://example.test/", seconds: 2,
  });
  assert.ok(calls.some((call) => call.path === "/api/browser/control" && call.method === "POST"));
  const output = window.document.querySelector("#browserOutput");
  assert.ok(output.textContent.includes("Titel: QA navigate"));
  assert.ok(output.textContent.includes("<b>unsafe</b>"));
  assert.equal(output.querySelector("b"), null);
  assert.match(window.document.querySelector("#browserStatus").textContent, /navigate bereit/);

  window.document.querySelector("#browserAction").value = "get_title";
  window.document.querySelector("#browserRun").click();
  await waitFor(() => browserRequests.length === 2);
  assert.equal(browserRequests[1].action, "get_title");

  window.document.querySelector("#browserAction").value = "wait";
  window.document.querySelector("#browserValue").value = "2";
  window.document.querySelector("#browserRun").click();
  await waitFor(() => browserRequests.length === 3);
  assert.equal(browserRequests[2].action, "wait");
  assert.equal(browserRequests[2].seconds, 2);

  window.document.querySelector("#browserNew").click();
  await waitFor(() => browserRequests.length === 4);
  assert.equal(browserRequests[3].action, "new_tab");
  await waitFor(() => window.document.querySelector("#browserOutput")
    .textContent.includes("QA new_tab"));

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "show_browser", args: { result: "<i>payload</i>" },
  })})`);
  assert.equal(window.document.querySelector(".panel.active").id, "panel-browser");
  assert.equal(window.document.querySelector("#browserOutput").textContent, "<i>payload</i>");
  assert.equal(window.document.querySelector("#browserOutput i"), null);
});

test("ui_action show_browser with empty args keeps the previous result", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "show_browser", args: { result: "Echtes Ergebnis" },
  })})`);
  assert.equal(window.document.querySelector("#browserOutput").textContent, "Echtes Ergebnis");

  // ui_control(show_browser) sendet leere Args und will nur das Panel oeffnen.
  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "show_browser", args: {},
  })})`);
  assert.equal(window.document.querySelector(".panel.active").id, "panel-browser");
  assert.equal(window.document.querySelector("#browserOutput").textContent, "Echtes Ergebnis");
});

test("browser panel maps the value field to seconds for wait_for too", async (t) => {
  const { window, browserRequests } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector("#browserAction").value = "wait_for";
  window.document.querySelector("#browserSelector").value = "#spaet";
  window.document.querySelector("#browserValue").value = "12";
  window.document.querySelector("#browserRun").click();
  await waitFor(() => browserRequests.length === 1);

  assert.equal(browserRequests[0].action, "wait_for");
  assert.equal(browserRequests[0].selector, "#spaet");
  assert.equal(browserRequests[0].seconds, 12);
});

test("runSelfReview sends own_source and the own-code button uses defaults", async (t) => {
  const { window, selfReviewRequests } = await makeRenderer();
  t.after(() => window.close());

  window.eval(`runSelfReview(['src/a.py'], { ownSource: true })`);
  await waitFor(() => selfReviewRequests.length === 1);
  assert.equal(selfReviewRequests[0].own_source, true);
  assert.deepEqual(selfReviewRequests[0].files, ["src/a.py"]);
  assert.equal(selfReviewRequests[0].think, false);
  assert.equal(selfReviewRequests[0].num_ctx, 32768);
  assert.equal(selfReviewRequests[0].temperature, 0.2);
  await waitFor(() => !window.document.querySelector("#srRun").disabled);

  window.document.querySelector("#srOwn").click();
  await waitFor(() => selfReviewRequests.length === 2);
  assert.equal(selfReviewRequests[1].own_source, true);
  assert.deepEqual(selfReviewRequests[1].files, [
    "backend/agent.py", "backend/tools.py", "backend/server.py", "frontend/renderer/app.js",
  ]);
  assert.equal(window.document.querySelector(".panel.active").id, "panel-selfreview");
});

test("parity panels expose all controls and renderer whitelists", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  for (const name of ["agents", "checkpoints", "memory", "mcp", "plan", "debug"]) {
    assert.ok(window.document.querySelector(`.act[data-panel="${name}"]`), `${name} button`);
    assert.ok(window.document.querySelector(`#panel-${name}`), `${name} panel`);
  }
  for (const name of ["subagent_done", "checkpoint_created", "memory_updated",
    "mcp_status", "show_plan", "hook_blocked", "show_run_log"]) {
    assert.ok(appSource.includes(`"${name}"`), `UI_ACTIONS ${name}`);
  }
  assert.match(appSource, /"memory",\s*"mcp",\s*"plan"/);
});

test("ui_action show_plan loads status and renders the plan as text", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "show_plan",
    args: { plan: "<img src=x onerror=alert(1)> plan", status: "awaiting_approval" },
  })})`);
  await waitFor(() => calls.some((call) => call.path === "/api/plan/status"));
  assert.equal(window.document.querySelector(".panel.active").id, "panel-plan");
  const area = window.document.querySelector("#planText");
  assert.ok(area.value.includes("<img"));
  assert.equal(area.querySelector("img"), null);
  assert.match(window.document.querySelector("#planState").textContent, /planning/);
});

test("ui_action show_checkpoints renders backend rows without HTML injection", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "show_checkpoints", args: {},
  })})`);
  await waitFor(() => calls.some((call) => call.path === "/api/checkpoints"));
  assert.equal(window.document.querySelector(".panel.active").id, "panel-checkpoints");
  const list = window.document.querySelector("#cpList");
  assert.match(list.textContent, /cp123/);
  assert.match(list.textContent, /src\/app\.py/);
  assert.match(list.textContent, /write_file/);
  assert.match(list.textContent, /123 Bytes/);
  assert.match(list.textContent, /2023/);
  assert.equal(list.querySelector("img"), null);
});

test("checkpoint history verifies a backup in isolation from its rewind action", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());

  await window.eval("loadCheckpoints()");
  const list = window.document.querySelector("#cpList");
  await waitFor(() => list.querySelectorAll("button").length === 2);
  const verify = [...list.querySelectorAll("button")].find((button) => button.textContent === "Prüfen");
  assert.ok(verify);
  verify.click();
  await waitFor(() => calls.some((call) => call.path === "/api/checkpoints" && call.body?.action === "verify"));
  await waitFor(() => /Originalziel unverändert/.test(window.document.querySelector("#cpStatus").textContent));
  assert.match(window.document.querySelector("#cpStatus").textContent, /Originalziel unverändert/);
  assert.equal(list.querySelectorAll("button").length, 2);
});

test("ui_action show_commands renders command names as plain text", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "show_commands",
    args: {
      commands: [{ name: "audit", description: "<img src=x onerror=alert(1)>" }],
      skills: [{ name: "forensic", description: "lesend" }],
    },
  })})`);
  const trace = window.document.querySelector("#traceBody");
  assert.match(trace.textContent, /\/audit/);
  assert.match(trace.textContent, /forensic/);
  assert.equal(trace.querySelector("img"), null);
});

test("ui_action show_commands renders the backend message field", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "show_commands", tool: "command_tool",
    args: {
      name: "audit", source: "skill",
      message: "Befehl /audit expanded:\nLies die Datei.",
    },
  })})`);
  const trace = window.document.querySelector("#traceBody");
  assert.match(trace.textContent, /Befehle\/Skills \(audit, skill\)/);
  assert.match(trace.textContent, /Lies die Datei/);
});

test("ui_action show_tools opens the catalog and renders safety flags as text", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "show_tools", args: { query: "runtime" },
  })})`);
  await waitFor(() => calls.some((call) => call.path === "/api/tools"));
  assert.equal(window.document.querySelector(".panel.active").id, "panel-tools");
  assert.match(window.document.querySelector("#toolsList").textContent, /runtime_analyze/);
  assert.match(window.document.querySelector("#toolsList").textContent, /read-only/);
  assert.doesNotMatch(window.document.querySelector("#toolsList").textContent, /write_file/);
  assert.equal(window.document.querySelector("#toolsFilter").value, "runtime");
});

test("ui_action mcp_status loads servers and hook_blocked stays plain text", async (t) => {
  const { window, calls } = await makeRenderer(undefined, [], null, false,
    "window.testLoadMcpEvents = loadMcpEvents;");
  t.after(() => window.close());

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "mcp_status", args: {},
  })})`);
  await waitFor(() => calls.some((call) => call.path === "/api/mcp/status"));
  assert.equal(window.document.querySelector(".panel.active").id, "panel-mcp");
  assert.match(window.document.querySelector("#mcpServers").textContent, /forum/);
  assert.match(window.document.querySelector("#mcpServers").textContent, /forum-server 1\.2\.0/);
  assert.match(window.document.querySelector("#mcpServers").textContent, /Pin stimmt/);
  assert.match(window.document.querySelector("#mcpServers").textContent, /abcdef123456/);
  assert.match(window.document.querySelector("#mcpServers").textContent, /invalid input schema/);
  assert.equal(window.document.querySelector("#mcpServers img"), null);
  assert.match(window.document.querySelector("#mcpStatus").textContent, /2 Tools/);

  await window.eval("testLoadMcpEvents()");
  assert.match(window.document.querySelector("#mcpEvents").textContent, /notifications\/message/);
  assert.match(window.document.querySelector("#mcpEvents").textContent, /<img src=x onerror=alert\(1\)>/);
  assert.equal(window.document.querySelector("#mcpEvents img"), null);
  await window.eval("testLoadMcpEvents()");
  assert.equal(window.document.querySelectorAll("#mcpEvents .parity-row").length, 1);

  await window.eval(`handleUiAction(${JSON.stringify({
    type: "ui_action", action: "hook_blocked",
    args: { hook: "PreToolUse", tool: "write_file", reason: "<b>blocked</b>" },
  })})`);
  const trace = window.document.querySelector("#traceBody");
  assert.match(trace.textContent, /PreToolUse/);
  assert.match(trace.textContent, /<b>blocked<\/b>/);
  assert.equal(trace.querySelector("b"), null);
});

test("activity panel tools loads the catalog on first click", async (t) => {
  const { window, calls } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector('.act[data-panel="tools"]').click();
  await waitFor(() => calls.some((call) => call.path === "/api/tools"));
  assert.equal(window.document.querySelector(".panel.active").id, "panel-tools");
});

test("renderMarkdown protects code blocks and groups consecutive list items", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  const codeHtml = await window.eval(
    "renderMarkdown(" + JSON.stringify("```\nx = `y` **z**\n```") + ")",
  );
  assert.doesNotMatch(codeHtml, /<code><code>/);
  assert.doesNotMatch(codeHtml, /<b>z<\/b>/);
  const listHtml = await window.eval("renderMarkdown(" + JSON.stringify("- a\n- b") + ")");
  assert.equal((listHtml.match(/<ul>/g) || []).length, 1);
  assert.equal((listHtml.match(/<li>/g) || []).length, 2);
});

test("REA events dedupe per stream_id, not by seq alone", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  const before = window.document.querySelector("#reaEvents").childElementCount;
  await window.eval(`appendReaEvent(${JSON.stringify({ seq: 1, stream_id: "a", event: "scan" })})`);
  await window.eval(`appendReaEvent(${JSON.stringify({ seq: 1, stream_id: "a", event: "scan" })})`);
  await window.eval(`appendReaEvent(${JSON.stringify({ seq: 1, stream_id: "b", event: "scan" })})`);
  const after = window.document.querySelector("#reaEvents").childElementCount;
  assert.equal(after - before, 2);
});

test("ui_action during a stream is deferred until the agent is idle", async (t) => {
  const { window, calls, chatStreamGate, projectStore } = await makeRenderer();
  t.after(() => window.close());
  const target = [...projectStore.values()][0];
  chatStreamGate.promise = new Promise((resolve) => { chatStreamGate.resolve = resolve; });

  window.document.querySelector("#input").value = "Deferred UI action";
  window.document.querySelector("#btnSend").click();
  await waitFor(() => window.document.querySelector("#traceBody").textContent
    .includes("nach Ende des Agentenlaufs ausgeführt"));
  assert.equal(calls.some((call) => call.path === `/api/projects/${target.id}/activate`), false);

  chatStreamGate.resolve();
  await waitFor(() => calls.some((call) => call.path === `/api/projects/${target.id}/activate`));
  assert.equal(window.document.querySelector("#projectName").textContent, target.name);
});

test("reopening the trace keeps the previous chronology", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`showTrace(); traceLine("tr-note", "wichtiger Hinweis"); hideTrace();`);
  assert.equal(window.document.querySelector("#trace").classList.contains("hidden"), true);
  // Den echten Button-Klick pf pruefen, nicht nur die interne Funktion.
  window.document.querySelector("#btnShowTrace").click();
  await waitFor(() => window.document.querySelector("#trace")
    .classList.contains("hidden") === false);
  assert.match(window.document.querySelector("#traceBody").textContent, /wichtiger Hinweis/);
});

test("show_diff renders its text into the dedicated inspect panel", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`handleUiAction(${JSON.stringify({
    action: "show_diff", args: { text: "--- alt\n+++ neu\n+Zeile" },
  })})`);
  await waitFor(() => window.document.querySelector("#inspectBody").textContent.includes("+Zeile"));
  assert.match(window.document.querySelector("#inspectTitle").textContent, /Diff/);
  assert.equal(window.document.querySelector("#panel-inspect").classList.contains("active"), true);
});

test("show_* platform actions activate the platform panel", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  for (const action of [
    "show_platform", "show_tasks", "show_schedule", "show_plugins",
    "show_profiles", "show_costs", "show_quality", "show_terminal",
  ]) {
    await window.eval(`handleUiAction(${JSON.stringify({ action, args: {} })})`);
    await waitFor(() => window.document
      .querySelector('.act[data-panel="platform"]').classList.contains("active"));
    assert.equal(window.document
      .querySelector("#panel-platform").classList.contains("active"), true, action);
    const output = window.document.querySelector("#platformOutput").textContent;
    assert.match(output, /"tasks": 1/, action);
    assert.match(output, /Plattform-Task/, action);
    assert.match(output, /"costEntries": 1/, action);
  }
});

test("platform panel shows worker RAM peaks and memory pressure", async (t) => {
  const workerFixture = {
    system: {
      available: true, used_percent: 42.5, available_bytes: 2 * 1024 ** 3,
      peak_used_percent: 71.2, lowest_available_bytes: 768 * 1024 ** 2,
      level: "normal", warning_percent: 80, critical_percent: 92,
    },
    workers: [{
      worker_id: "vector-index:IDX-1", kind: "vector-index", label: "Indexlauf",
      state: "active", rss_bytes: 512 * 1024 ** 2, peak_rss_bytes: 768 * 1024 ** 2,
      sample_count: 3, shared_process: true,
      system: { level: "warning" },
    }],
    active_workers: 1, finished_workers: 0,
  };
  const { window } = await makeRenderer(
    undefined, [], null, false, "", false, [], { running: false }, workerFixture,
  );
  t.after(() => window.close());
  await window.eval(`handleUiAction(${JSON.stringify({ action: "show_platform", args: {} })})`);
  await waitFor(() => window.document
    .querySelector("#workerMemoryStatus").textContent.includes("System-RAM"));
  const text = window.document.querySelector("#workerMemoryStatus").textContent;
  assert.match(text, /System-RAM 42\.5 %/);
  assert.match(text, /2\.0 GiB frei/);
  assert.match(text, /Druck normal/);
  assert.match(text, /Spitze 71\.2 %/);
  assert.match(text, /Indexlauf/);
  assert.match(text, /Spitze 768\.0 MiB/);
  assert.match(text, /geteilt/);
});

test("platform panel shows memory pressure handling actions", async (t) => {
  const pressureFixture = {
    system: {
      available: true, used_percent: 94.2, available_bytes: 512 * 1024 ** 2,
      peak_used_percent: 94.2, level: "critical", warning_percent: 80,
      critical_percent: 92,
    },
    workers: [],
    active_workers: 0,
    finished_workers: 0,
    pressure_actions: [
      {
        at: 1, level: "critical", action: "tool_result_cache_cleared",
        detail: "4 Einträge, 2048 Byte freigegeben",
      },
      {
        at: 2, level: "critical", action: "vector_index_jobs_cancelled",
        detail: "2 nicht-kritische Jobs abgebrochen (IDX-a, IDX-b); 1 kritische Jobs behalten",
      },
    ],
    pressure_handling: {
      last_level: "critical", last_reaction_at: 2, cooldown_seconds: 30,
    },
  };
  const { window } = await makeRenderer(
    undefined, [], null, false, "", false, [], { running: false }, pressureFixture,
  );
  t.after(() => window.close());
  await window.eval(`handleUiAction(${JSON.stringify({ action: "show_platform", args: {} })})`);
  await waitFor(() => window.document
    .querySelector("#workerMemoryStatus").textContent.includes("Druckreaktion"));
  const text = window.document.querySelector("#workerMemoryStatus").textContent;
  assert.match(text, /Druck critical/);
  assert.match(text, /Cache geleert: 4 Einträge, 2048 Byte freigegeben/);
  assert.match(text, /Indexjobs abgebrochen: 2 nicht-kritische Jobs abgebrochen/);
});

test("editor view state is saved and restored when switching tabs", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const saved = [];
  const restored = [];
  window.monaco.editor.create = () => ({
    setModel: () => {},
    getModel: () => ({}),
    saveViewState: () => {
      const state = { cursor: saved.length + 1 };
      saved.push(state);
      return state;
    },
    restoreViewState: (state) => restored.push(state),
    focus: () => {},
    onDidChangeCursorPosition: () => {},
    revealLineInCenter: () => {},
    setPosition: () => {},
  });

  // Erst den Editor aufbauen lassen, sonst sehen beide activateTab()-Aufrufe
  // noch kein `editor` und es gibt nichts zu sichern.
  await window.eval(`openFile("a.py")`);
  await waitFor(() => window.document.querySelector("#sbLang")?.textContent === "Python");
  await window.eval(`openFile("b.py")`);
  await waitFor(() => saved.length >= 1);
  await window.eval(`activateTab("a.py")`);
  await waitFor(() => saved.length >= 2);
  assert.deepEqual(restored.at(-1), { cursor: 1 });
});

test("editor tabs use a tablist with roving tabindex", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  await window.eval(`openFile("a.py"); openFile("b.py");`);
  await waitFor(() => window.document.querySelectorAll('#tabs [role="tab"]').length === 2);
  const host = window.document.querySelector("#tabs");
  assert.equal(host.getAttribute("role"), "tablist");
  const tabs = [...host.querySelectorAll('[role="tab"]')];
  assert.ok(tabs.length >= 1);
  assert.equal(tabs.filter((el) => el.getAttribute("tabindex") === "0").length, 1);
  assert.equal(tabs.filter((el) => el.getAttribute("tabindex") === "-1").length, tabs.length - 1);
});

test("deferred drain stops when a new run starts instead of spinning", async (t) => {
  const expose = "window.__t = { get deferred() { return deferredUiActions; },"
    + " get busy() { return state.busy; }, set busy(v) { state.busy = v; } };";
  const { window, fileContents } = await makeRenderer(
    undefined, undefined, undefined, false, expose);
  t.after(() => window.close());

  fileContents.set("drain.py", "x = 1\n");
  await window.eval(`
    window.__t.deferred.push({ action: "open_file", args: { path: "drain.py" } });
    window.__t.busy = true;
    void drainDeferredUiActions();
  `);
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(await window.eval(
    `!!document.querySelector('#tabs .tab[title="drain.py"]')`), false);
  assert.equal(await window.eval(`window.__t.deferred.length`), 1);
  await window.eval(`window.__t.busy = false; void drainDeferredUiActions();`);
  await waitFor(() => window.document.querySelector('#tabs .tab[title="drain.py"]'));
});

test("focus_chat restores a collapsed chat panel", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());

  window.document.querySelector("#chatPanel").classList.add("collapsed");
  await window.eval(`handleUiAction(${JSON.stringify({ action: "focus_chat", args: {} })})`);
  assert.equal(window.document.querySelector("#chatPanel").classList.contains("collapsed"), false);
});

test("repeated project switching keeps opening every project", async (t) => {
  const { window, calls, projectStore } = await makeRenderer();
  t.after(() => window.close());

  for (const name of ["Alpha", "Beta", "Gamma", "Delta"]) {
    window.document.querySelector("#projectNew").click();
    await answerDialog(window, name);
    await waitFor(() => window.document.querySelector("#projectName").textContent === name);
  }
  const projects = [...projectStore.values()];
  for (let index = 0; index < projects.length * 3; index++) {
    const target = projects[index % projects.length];
    window.document.querySelector("#projectCurrent").click();
    const item = [...window.document.querySelectorAll("#projectList .proj-item")]
      .find((entry) => entry.textContent.includes(target.name));
    assert.ok(item, `Projekt ${target.name} fehlt in der Liste`);
    item.click();
    await waitFor(() => window.document.querySelector("#projectName").textContent === target.name);
    assert.ok(calls.some((call) => call.path === `/api/projects/${target.id}/activate`));
  }
});

test("repeated switching with dirty tabs confirms each discard", async (t) => {
  const { window, projectStore } = await makeRenderer();
  t.after(() => window.close());

  for (const name of ["DirtyA", "DirtyB"]) {
    window.document.querySelector("#projectNew").click();
    await answerDialog(window, name);
    await waitFor(() => window.document.querySelector("#projectName").textContent === name);
  }
  const projects = [...projectStore.values()];
  for (let index = 0; index < 6; index++) {
    await window.eval(`openFile("src/dirty.py")`);
    const model = window.monaco.editor.getModels()
      .find((item) => item.uri.toString().includes("dirty.py"));
    model.getValue = () => "lokal = 2\n";
    model.onChange();
    await waitFor(() => window.document.querySelector('.tab[title="src/dirty.py"].dirty'));

    const target = projects[index % projects.length];
    window.document.querySelector("#projectCurrent").click();
    const item = [...window.document.querySelectorAll("#projectList .proj-item")]
      .find((entry) => entry.textContent.includes(target.name));
    item.click();
    await waitFor(() => !window.document.querySelector("#appDialog").classList.contains("hidden"));
    window.document.querySelector("#dialogConfirm").click();
    await waitFor(() => window.document.querySelector("#projectName").textContent === target.name);
  }
});

test("missing project folder is reassigned before the project opens", async (t) => {
  const { window, calls, projectStore } = await makeRenderer();
  t.after(() => window.close());

  for (const name of ["Verschollen", "Aktiv"]) {
    window.document.querySelector("#projectNew").click();
    await answerDialog(window, name);
    await waitFor(() => window.document.querySelector("#projectName").textContent === name);
  }
  const project = [...projectStore.values()].find((entry) => entry.name === "Verschollen");
  assert.ok(project);
  project.workspace = "C:/geloescht/temp";
  project.workspace_exists = false;
  await window.eval("loadProjects()");

  window.document.querySelector("#projectCurrent").click();
  let item = [...window.document.querySelectorAll("#projectList .proj-item")]
    .find((entry) => entry.textContent.includes("Verschollen"));
  assert.ok(item.textContent.includes("Ordner fehlt"), item.outerHTML);
  item.click();

  await answerDialog(window, "");
  await waitFor(() => calls.some((call) => call.path === `/api/projects/${project.id}/workspace`));
  assert.equal(project.workspace, "D:/infliction-qa");
  await waitFor(() => window.document.querySelector("#projectName").textContent === "Verschollen");
  assert.ok(calls.some((call) => call.path === `/api/projects/${project.id}/activate`));

  window.document.querySelector("#projectCurrent").click();
  item = [...window.document.querySelectorAll("#projectList .proj-item")]
    .find((entry) => entry.textContent.includes("Verschollen"));
  assert.ok(!item.textContent.includes("Ordner fehlt"));
});

test("project knowledge searches, stores notes and renders ui actions", async (t) => {
  const { window, calls, projectStore } = await makeRenderer();
  t.after(() => window.close());
  const project = [...projectStore.values()][0];

  window.document.querySelector('[data-panel="knowledge"]').click();
  window.document.querySelector("#projKbContent").value = "BLUE_HARBOR muss true sein";
  window.document.querySelector("#projKbTitle").value = "interne Notiz";
  window.document.querySelector("#projKbAdd").click();
  await waitFor(() => window.document.querySelector("#projKbResults").textContent.includes("interne Notiz"));
  assert.ok(calls.some((call) => call.path === `/api/projects/${project.id}/knowledge` && call.method === "POST"));

  window.document.querySelector("#projKbQuery").value = "BLUE_HARBOR";
  window.document.querySelector("#projKbSearch").click();
  await waitFor(() => window.document.querySelector("#projKbResults").textContent.includes("interne Notiz"));
  assert.ok(calls.some((call) => call.path === `/api/projects/${project.id}/knowledge` && call.method === "GET"));

  await window.eval(`handleUiAction({
    action: "show_project_knowledge",
    args: { query: "", entries: [
      { title: "Agentenwissen", source: "web_fetch", content: "<img src=x onerror=alert(1)>", updated: 1,
        content_hash_valid: true, content_truncated: true,
        matched_versions: [{ historical: true, content: "Fruehere API-Aussage", content_sha256: "abcdef0123456789" }] },
      { title: "Beschaedigt", source: "web_fetch", content: "", content_hash_valid: false, content_truncated: false },
    ] },
  })`);
  const results = window.document.querySelector("#projKbResults");
  assert.ok(results.textContent.includes("Agentenwissen"));
  assert.ok(results.textContent.includes("Historische Version"));
  assert.ok(results.textContent.includes("Fruehere API-Aussage"));
  assert.ok(results.textContent.includes("abcdef012345"));
  assert.ok(results.textContent.includes("Auszug gekürzt"));
  assert.ok(results.textContent.includes("Beschaedigt"));
  assert.ok(results.textContent.includes("SHA-256-Fehler"));
  assert.ok(!results.textContent.includes("secret modified body"));
  assert.equal(results.querySelector("img"), null);
  assert.equal(window.document.querySelector("#projKbCount").textContent, "2");
});

test("global shortcuts ignore editable targets and extra modifiers", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const sidebar = window.document.querySelector("#sidebar");
  const quickOpen = window.document.querySelector("#quickOpen");
  const input = window.document.querySelector("#input");

  input.focus();
  input.dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "b", ctrlKey: true, bubbles: true,
  }));
  assert.equal(sidebar.classList.contains("collapsed"), false);
  input.dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "p", ctrlKey: true, bubbles: true,
  }));
  assert.equal(quickOpen.classList.contains("hidden"), true);

  window.document.dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "p", ctrlKey: true, shiftKey: true, bubbles: true,
  }));
  assert.equal(quickOpen.classList.contains("hidden"), true);
  window.document.dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "b", ctrlKey: true, altKey: true, bubbles: true,
  }));
  assert.equal(sidebar.classList.contains("collapsed"), false);

  window.document.dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "b", ctrlKey: true, bubbles: true,
  }));
  assert.equal(sidebar.classList.contains("collapsed"), true);
});

test("REA snapshot after reconnect restores status and is not deduped", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const state = window.document.querySelector("#reaState");
  const snapshot = { event: "snapshot", seq: 0, stream_id: "s1", capabilities: { mode: "readonly" } };

  await window.eval(`appendReaEvent(${JSON.stringify(snapshot)})`);
  await waitFor(() => state.textContent.includes("Manifest: readonly"));

  // Simuliert den Reconnect: der gleiche Snapshot (seq=0) kommt erneut und
  // muss den Status wiederherstellen, statt in der Dedup zu verschwinden.
  state.textContent = "REA-Stream getrennt";
  await window.eval(`appendReaEvent(${JSON.stringify(snapshot)})`);
  assert.match(state.textContent, /Manifest: readonly/);

  // Event-Dedup bleibt aktiv, ein neuer stream_id-Sequenzstart aber nicht.
  const host = window.document.querySelector("#reaEvents");
  const beforeRows = host.childElementCount;
  await window.eval(`appendReaEvent(${JSON.stringify({ seq: 5, stream_id: "s1", event: "scan" })})`);
  await window.eval(`appendReaEvent(${JSON.stringify({ seq: 5, stream_id: "s1", event: "scan" })})`);
  assert.equal(host.childElementCount, beforeRows + 1);
  await window.eval(`appendReaEvent(${JSON.stringify({ seq: 3, stream_id: "s2", event: "scan" })})`);
  assert.equal(host.childElementCount, beforeRows + 2);
});

test("api() aborts a hanging request with a clear error", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const originalFetch = window.fetch;
  window.fetch = (_url, options) => new Promise((_resolve, reject) => {
    options?.signal?.addEventListener("abort", () => {
      const error = new Error("Aborted");
      error.name = "AbortError";
      reject(error);
    });
  });
  try {
    await assert.rejects(
      () => window.eval('api("/api/health", { timeoutMs: 20 })'),
      /Zeitueberschreitung/,
    );
  } finally {
    window.fetch = originalFetch;
  }
});

test("offline fallback never claims the agent is ready", async (t) => {
  const { window } = await makeRenderer("file:///C:/Infliction/renderer/index.html");
  t.after(() => window.close());
  assert.match(window.document.querySelector("#sbMsg").textContent, /Backend nicht erreichbar/);
  assert.doesNotMatch(window.document.querySelector("#sbAgent").textContent, /Agent bereit/);
});

test("vault unlock replaces a stale connection error with the password error", async (t) => {
  const { window, vaultGate } = await makeRenderer();
  t.after(() => window.close());
  await window.eval(`showUnlock({ key_dir: "C:/keys" })`);
  const error = window.document.querySelector("#unlockErr");
  error.textContent = "Fehler: Backend nicht erreichbar";
  vaultGate.ok = false;

  await window.eval(`doUnlock()`);

  assert.equal(error.textContent, "Falsches Passwort.");
  assert.equal(error.classList.contains("hidden"), false);
});

test("successful vault unlock clears the locked agent status", async (t) => {
  const { window } = await makeRenderer(undefined, [], null, false, "", true);
  t.after(() => window.close());
  assert.equal(window.document.querySelector("#sbAgent").textContent, "Vault gesperrt");

  await window.eval(`showUnlock({ key_dir: "C:/keys" })`);
  window.document.querySelector("#unlockPw").value = "geheim";
  await window.eval(`doUnlock()`);

  await waitFor(() => window.document.querySelector("#sbAgent").textContent === "Agent bereit");
  assert.equal(window.document.querySelector("#sbAgent").classList.contains("busy"), false);
});

test("quick open returns focus to the element that opened it", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  const input = window.document.querySelector("#input");
  input.focus();
  assert.equal(window.document.activeElement, input);

  await window.eval(`showQuickOpen()`);
  assert.equal(window.document.activeElement, window.document.querySelector("#qoInput"));
  window.document.dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "Escape", bubbles: true, cancelable: true,
  }));

  assert.equal(window.document.querySelector("#quickOpen").classList.contains("hidden"), true);
  assert.equal(window.document.activeElement, input);
});

test("chat toggle is documented and always reachable", async (t) => {
  const { window } = await makeRenderer();
  t.after(() => window.close());
  assert.match(window.document.querySelector(".shortcuts").textContent, /Strg\+L\s+Chat ein-\/ausblenden/);
  const toggle = window.document.querySelector("#chatToggle");
  assert.ok(toggle, "dauerhaft sichtbarer Chat-Toggle fehlt");

  toggle.click();
  assert.equal(window.document.querySelector("#chatPanel").classList.contains("collapsed"), true);
  toggle.click();
  assert.equal(window.document.querySelector("#chatPanel").classList.contains("collapsed"), false);
});

test("explorer keeps keyboard focus after a context-menu action", async (t) => {
  const { window, files } = await makeRenderer();
  t.after(() => window.close());
  files.add("src/alpha.py");
  window.document.querySelector('[data-act="refresh"]').click();
  await waitFor(() => window.document.querySelector('.node[data-path="src/alpha.py"]'));

  const node = window.document.querySelector('.node[data-path="src/alpha.py"]');
  node.focus();
  node.dispatchEvent(new window.Event("contextmenu", { bubbles: true, cancelable: true }));
  window.document.querySelector('#appContextMenu [role="menuitem"]').click();

  await waitFor(() => window.document.querySelector('.tab[title="src/alpha.py"]'));
  assert.equal(window.document.activeElement?.dataset?.path, "src/alpha.py");
});

test("explorer tree supports arrow keys, enter and keeps focus after rerender", async (t) => {
  const { window, files } = await makeRenderer();
  t.after(() => window.close());
  files.add("src/alpha.py");
  files.add("docs/readme.md");
  window.document.querySelector('[data-act="refresh"]').click();
  await waitFor(() => window.document.querySelectorAll("#tree .node").length >= 2);

  const tree = window.document.querySelector("#tree");
  tree.focus();
  tree.dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "ArrowDown", bubbles: true, cancelable: true,
  }));
  let nodes = [...tree.querySelectorAll(".node")];
  assert.equal(window.document.activeElement, nodes[0]);

  nodes[0].dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "ArrowDown", bubbles: true, cancelable: true,
  }));
  nodes = [...tree.querySelectorAll(".node")];
  assert.equal(window.document.activeElement, nodes[1]);

  nodes[1].dispatchEvent(new window.KeyboardEvent("keydown", {
    key: "Enter", bubbles: true, cancelable: true,
  }));
  await waitFor(() => window.document.querySelector('.tab[title="docs/readme.md"]'));
  assert.equal(window.document.activeElement?.dataset?.path, "docs/readme.md");
});
