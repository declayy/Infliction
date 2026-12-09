# Infliction Full Completion Audit Plan

> **For agentic workers:** Use `superpowers:executing-plans` when executing this plan. Tasks use checkbox syntax and must be completed in order where they share state.

**Goal:** Stabilize and validate Infliction end to end: conversation/task continuity, reliable code work, fast first response, model routing, workspace actions, persistent knowledge, desktop packaging, and the user-requested five varied workflow trials.

**Architecture:** Preserve the current Electron renderer and FastAPI/Python agent unless evidence shows a structural defect. Use deterministic unit and integration tests around model boundaries, isolated temporary workspaces for filesystem/UI checks, and real model trials only when a free authorized provider or local model is available and the machine is safe to load.

**Tech Stack:** Electron, vanilla JavaScript, Python, FastAPI, Ollama, OpenAI-compatible provider APIs, `unittest`, Node built-in test runner.

**Spec:** User's active Infliction completion goal and the project README; existing `docs/superpowers/specs/targeted-file-replacement.md` remains the narrow spec for that already implemented capability.

## Global Constraints

- Keep all Infliction source edits under `C:\Users\Gstv\Documents\Default Project\codepilot`.
- Preserve `backend/data` encrypted user chats, knowledge, vault, and provider credentials.
- Do not overwrite or publish an executable until the current source passes relevant tests and the built executable is verified.
- Keep the default model Qwythos Mythos; local models are optional, and provider free-tier availability/uncensored behavior must be accurately labeled rather than promised.
- No task-specific history may leak into a new unrelated conversation; confirmed follow-ups must retain the active task and cancellation must preserve useful state.
- Every coding change gets a regression test before the fix and a post-change test run.
- Avoid long stress tests or live local-model generations while the PC is exhibiting unresolved thermal/performance problems.

## Review Focus

- A user acknowledgement after an assistant clarification resumes only that pending task; unrelated requests do not inherit old topics.
- Reflection is one internal review pass and cannot create a second task, tool cycle, or repeated trace spam.
- Token exhaustion, provider failure, and cancellation retain partial output/context and never present a truncated response as completed.
- File/explorer buttons and drive/workspace changes work through the renderer, API, and filesystem without escaping the workspace.
- First-token latency and unnecessary reasoning/tool rounds are measured separately from total completion time.
- A completed task is supported by actual artifact, execution/test evidence, and a clear status; questions are asked only for blocking ambiguity.
- Desktop packaging launches the current backend and renderer with the correct icon and isolated per-user data.

---

### Task 1: Establish a safe, reproducible baseline

**Files:** project source tree, tests, README, release metadata.

- [x] Confirm source path, existing docs, package scripts, and lack of Git metadata.
- [x] Run existing backend suite and record result (237 tests passed on 2026-11-18).
- [x] Make a source-only rollback archive outside the project, excluding encrypted user data, dependency trees, and generated releases (30 files, 950,405 bytes, `outputs/infliction-source-backup-2026-11-18`).
- [x] Record hashes and timestamps for the changed source and current desktop/release executables. Desktop `infliction.exe` (2026-11-17 12:51) predates current backend source (2026-11-18); do not deploy it as current. SHA-256: `backend/server.py` `A48F9A3A4982AB9D8EB0A52B2C45E21927B1152F8145848AE59E9B1CB7F7E5D5`; `backend/providers.py` `966B365FCD34B49061F999009AE41E8C2FC75A42A14C5B2F3AFC66D38921C944`; backend exe `BA6A6870BEF5609B9F758A869496E15C8AFB8353B69E51D3347A42F7549427FD`; release exe `F9B5193DF4EAE0F164799215C0971C6723DB8014EFCAD6895E1BCE83C96D104F`; desktop exe `496A1833BA4FBBF11052E0E8FC1B7A59D7E73F8616A0E3F2686E10B87672BCB4`.
- [x] Run Python and JavaScript syntax checks; inventory installed Python dependencies and available local model/provider options without exposing credentials. Local model manifests are present under `E:\.ollama\models`, including Qwythos Mythos Q4_K_M, Dolphin Coder 7B, and Dolphin Mistral 7B. The Ollama endpoint has no response, there is no Ollama process/service or configured provider, and the PC's thermal/performance issue is unresolved, so no local generation was started.

### Task 2: Agent task continuity, execution, and answer quality

**Files:** `backend/agent.py`, `backend/server.py`, `backend/tests/test_agent_reflection.py`, `backend/tests/test_chat_persistence.py`.

- [ ] Trace task classification, pending-task resolution, action announcements, cancellation, tool scheduling, reflection, review, completion claims, and partial persistence.
- [ ] Add missing regressions for unrelated-topic switches, clarification with an unfinished task, acknowledgement after cancellation, and no-task announcements.
- [ ] Ensure reflection cannot restart work or emit token-sized fragments as separate trace entries.
- [ ] Validate graceful continuation/fallback after model token limits, timeouts, and stream disconnects without losing the original request or partial work.
- [ ] Measure initial response start separately from task completion under mocked delayed/model calls; keep routine conversation on the fast path.
- A delayed-model regression now records time to the first status and first text separately and verifies a simple conversation emits status before awaiting the model's 60 ms delay; task timing and live-provider timing remain unmeasured.
- Token-limit repair now merges resumed output with the partial answer, removing exact repeated sentence/punctuation boundaries without cutting partial-word overlaps. Regression tests reproduced sentence duplication before the fix. The complete backend suite passes 249 tests. Broader timeout/disconnect/provider exhaustion work remains open.

### Task 3: Provider/model routing and local-model policy

**Files:** `backend/providers.py`, `backend/ollama_client.py`, `backend/agent.py`, `backend/tests/test_providers.py`, `backend/tests/test_ollama_client.py`.

- [ ] Audit free-tier API selection, model metadata, rate/token/timeout retries, partial-stream handling, and local fallback ordering.
- [ ] Verify Qwythos Mythos remains the default tool-capable local model and the user-visible local list excludes models not approved by the existing uncensored policy.
- [ ] Add tests for provider exhaustion, mid-stream errors, token-limit partial output, retries that must not duplicate already-applied tool calls, and no available fallback.
- The OpenAI-compatible SSE client now has transport-level tests for streamed content, fragmented tool-call JSON, normalized payloads, token-limit finish reasons, and socket disconnect during a partial tool call. The router resets visible partial text and falls back without emitting that incomplete tool call. Additional router tests verify non-retryable auth failures stop immediately and exhausted fallbacks report the final provider error. Current backend suite: 249 passing tests.
- [ ] Confirm API keys stay encrypted and are never returned in API responses or frontend state.
- [x] Remove wildcard CORS from the loopback-only API; regression test proves an arbitrary website receives no wildcard CORS grant (242 backend tests pass after current changes).

### Task 4: Workspace, persistence, and knowledge behavior

**Files:** `backend/tools.py`, `backend/projects.py`, `backend/server.py`, related backend tests.

- [ ] Verify every filesystem route, path traversal/symlink edge, drive switch, create/rename/delete/save path, and project switch against isolated temporary workspaces.
- [ ] Verify cancellation and app restart preserve the user-visible partial answer and correct project history.
- [ ] Verify web research persists fetched source-backed knowledge, avoids treating search snippets as verified facts, retrieves relevant knowledge across paraphrases, and keeps project knowledge isolated.
- [ ] Add missing edge-case tests rather than weakening existing assertions.
- Junction audit found that Explorer/API listing and recursive search could expose files reached through external Windows directory junctions. The workspace now filters symlink/junction entries from listings, search, agent scans, and test discovery; recursive delete/rename refuse folders containing link-like entries. The API delete route now delegates to the same guarded workspace deletion path. A regression first reproduced a 200 response while attempting to delete a parent containing an external junction, then passed after the fix; external content remains unchanged. Full suites after the route fix: 254 backend tests and 15 renderer tests pass. Other filesystem mutation and persistence cases remain open.
- Added an API integration test across `ProjectStore` and FastAPI routes: two projects retain separate stored messages and workspace paths while activating each in turn. The full backend suite now passes 255 tests; renderer suite remains 15 passing tests. Restart restoration, cancellation during project transitions, and the remaining end-to-end persistence cases are still open.
- Chat endpoint validation now rejects a deleted or unknown `project_id` with HTTP 404 before starting generation. Previously it treated a missing project as empty history, started work without the user's persisted context, and ignored the failed initial save. Regression coverage passes; complete suites now: 256 backend, 15 renderer tests. Cancellation after project deletion and remaining persistence cases still need audit.
- Renderer chat handling now reads FastAPI error details, distinguishes HTTP failures from a backend connection failure, and marks a stream with an error but no `final`/`done` event as incomplete rather than `Fertig`. Incomplete output is visibly labeled and retained with an incomplete marker in local history. Two new renderer regressions reproduced both failures before the change. Latest verification: 256 backend tests, 17 renderer tests, JS syntax and Python compile checks pass.
- Rechecked after the latest UI changes: the 404 case now renders FastAPI's project reload instruction (rather than the obsolete backend-offline hint), and a midstream provider failure stays visibly partial and reports `Antwort unvollständig`; both regression tests pass. Five real model workflows and packaged EXE verification remain outstanding.
- Model routing audit found the default Qwythos local path had no API fallback, even when API providers were explicitly enabled. It now tries enabled APIs after retryable local failures, including a missing local model; auth failures remain terminal. Two regressions cover token-limit and missing-model cases. Full verification: 258 backend tests, 17 renderer tests, JS and Python syntax checks pass. Real model trials remain unavailable on the current machine (Ollama endpoint and Infliction server are offline; no API keys are present in the environment), so five-workflow answer-quality/latency claims remain unverified.

### Task 5: Renderer controls and Electron lifecycle

**Files:** `frontend/renderer/app.js`, `frontend/renderer/index.html`, `frontend/renderer/styles.css`, `frontend/main.js`, `frontend/preload.js`, frontend tests/package scripts.

- [ ] Exercise every `data-act` button and explicit control: open folder, create file/folder, save, delete, refresh, drive selection, search, project create/switch/rename/delete, provider save/fetch, send/stop/clear, quick-open, shortcuts, vault unlock, and external links.
- [ ] Verify NDJSON events, aborted streams, empty/error/fallback responses, and persisted history render correctly without duplicated messages or reflection spam.
- [x] Add a lightweight automated renderer/API interaction suite using available dependencies or a small deterministic harness; do not depend on a visible desktop session for unit checks. `frontend/npm test`: 15 passing tests cover file create/save, both folder-create controls, tree selection/delete, refresh, search and quick-open, workspace and drive changes, project create/switch/rename/delete, provider save/free-model filtering/fallback toggle/removal, NDJSON fallback/reflection rendering and settings toggles, cancellation context retention, and serialized history clearing. Regressions found and fixed: a new project inherited the old in-memory chat, and sends could race with server-side history clearing.
- [ ] Check startup on an occupied default port, backend spawn/exit/error, double launch, packaged workspace/data paths, and orderly shutdown.
- Runtime note: Electron 45.3.4 / electron-builder 26.18.1 resolve and pass version checks, but an isolated Electron app launch was rejected twice by the command execution policy (`blocked by policy`, no detailed reason returned). The current desktop executable was not started or replaced. Ollama's local API timed out and no API provider is configured, so live model trials remain unavailable.
- Packaging recheck: `frontend/assets/infliction.ico` has a valid ICO header with three images. Source Python and the existing `backend/dist/Infliction-Backend.exe --infliction-smoke-test` both pass the short smoke path. Existing backend exe (2026-11-17 15:40), release exes (2026-11-16 and 2026-11-17), and Desktop `Infliction.exe` (2026-11-17 12:51) predate the active source changes dated 2026-11-18. No replacement build was started because the PC's severe temperature/throttling problem remains unresolved; desktop executable remains stale.

### Task 6: Five varied end-to-end workflow trials

**Files:** isolated temporary trial workspaces and a reproducible QA report under `docs/`.

- [ ] Discord bot: scaffold a safe bot, token guard, dependencies, and offline tests; never request or expose a real token.
- [ ] Two-player local Tic-Tac-Toe executable: implement rules, mouse controls, win/draw/reset states, tests, build, and smoke launch.
- [ ] Website: build a responsive multi-section site with working navigation/form behavior and verify generated artifacts.
- [ ] Data task: analyze a provided/generated CSV, state assumptions, validate edge cases, and produce reproducible outputs.
- [ ] Refactor/bug-fix task: inspect an existing small codebase, write a failing regression, repair, and prove the test passes.
- [ ] For every trial record first-token latency, total time, model/fallback used, tools, tests/build result, artifact completeness, task leakage, redundant steps, and unsupported completion claims.
- [ ] Run real model trials only on a functioning free API or available uncensored local model; distinguish mocked orchestration coverage from actual model quality.

### Task 7: Packaging and delivery audit

**Files:** `backend/build_exe.py`, Electron packaging config, release folder, desktop executable.

- [ ] Confirm package metadata, icon resources, backend inclusion, user-data location, and portable output name.
- [ ] Resolve the full npm audit findings before packaging. Electron is 45.3.4 and electron-builder is 26.18.1; a fresh audit reports 11 build-tree findings (5 moderate, 6 high, no critical). An isolated `minimatch@11.0.9` override removed the moderate findings but left 9 high findings and was not applied because builder compatibility was not verified and picomatch remains affected. `npm audit --omit=dev` is not sufficient because Electron is packaged from a devDependency. Run a packaging compatibility check after the machine can safely build.
- [ ] Build the current source only after the machine is stable enough for compilation.
- [ ] Run backend executable smoke test and launch the Electron distribution in an isolated test profile.
- [ ] Confirm the built artifact timestamp/hash matches the tested source and only then replace the desktop executable.

### Task 8: Completion audit

- [ ] Run the full backend suite and renderer suite after the final edit. Latest run after current provider/UI changes: 258 backend tests and 17 renderer tests pass; rerun after remaining implementation changes.
- [ ] Run syntax, packaging, API, persistence, and runtime checks for every changed subsystem.
- [ ] Inspect the final diffs/changed-file inventory and current process/runtime state.
- [ ] Document remaining external dependencies or untestable real-provider conditions; do not mark the goal complete while any required workflow lacks evidence.

### 2026-11-18 continuation update

- Five targeted, scripted workflow simulations were run and documented in `docs/qa/2026-11-18-offline-workflow-simulation.md`: Discord bot, local two-player game EXE orchestration, website repair, CSV artifact validation, and refactor/test repair. Result: 5 tests passed in 1.225 seconds. These verify orchestration and recovery paths only; they do not establish real model answer quality, latency, a functional game executable, live Discord behavior, or complete data analysis.
- Re-ran the current full backend suite: 258 tests passed in 11.846 seconds, including the backend smoke test. Re-ran the renderer suite: 17 tests passed in 6.115 seconds.
- Current environment inspection: no Ollama or Infliction API listener on ports 11434/8377. No live-model or first-token measurements can be collected without a reachable provider. Do not start local inference or packaging while the reported CPU thermal/throttling issue remains unresolved.
- Desktop packaging remains stale relative to the 2026-11-18 source and is not verified as the delivered current build. Actual five varied live-model trials, current EXE build/launch, and desktop replacement remain open gates.
- Fresh `npm audit --json` reconfirmed 11 development-tree findings (5 moderate, 6 high, 0 critical). `npm audit fix --dry-run` made no changes; the registry's suggested fix is a major `electron-builder` downgrade to 25.1.0. No dependency change was applied without a packaging compatibility build, which remains deferred until the CPU issue is stable.
- Startup fallback regression reproduced that a file-loaded renderer ignored Electron's selected port and sent eight startup requests to fixed port 8377, even when the selected backend URL was port 19432. An intermediate query-parameter fix was rejected after security review because the fallback had not completed the instance handshake. The final behavior loads the offline renderer with no API address; renderer tests confirm file mode sends no requests, and an Electron main-process VM test confirms the fallback passes no unverified URL.
- A backend startup regression proves `INFLICTION_PORT=19432` is passed to Uvicorn on loopback. Latest full suites after the fail-closed fallback change: 259 backend tests passed in 11.729 seconds, 19 renderer tests passed in 6.164 seconds, and syntax checks for `main.js`, `renderer/app.js`, and `tests/main-startup.test.cjs` passed. The Electron port-selection/spawn-to-HTTP handoff still lacks a live Electron integration test; current evidence covers backend environment binding and offline fallback separately.
- Re-ran the lightweight smoke command against both `backend/dist/Infliction-Backend.exe` and Python source; both pass. Artifact inventory confirms the candidate portable exe is dated 2026-11-17 14:32 and the Desktop copies are dated 2026-11-17 12:51, while source has 2026-11-18 edits; the hashes differ. These smoke checks do not validate the Electron bundle, current source packaging, or GUI launch. No build or Desktop overwrite was attempted.
- Read-only 7-Zip archive listings of both the Desktop portable and current release portable show entries for `ffmpeg.dll`, `resources/app.asar`, and `resources/Infliction-Backend.exe`. The archive header's recorded `ffmpeg.dll` CRC32 is `011481CF` in both and matches the loose `frontend/release/win-unpacked/ffmpeg.dll` CRC32 (2,927,616 bytes). Listing/metadata does not decompress or validate the archived payload and does not prove Windows extraction/loading succeeds. Defender threat-detection query returned no entries and no Infliction/Electron/Ollama processes are currently running.
- Windows Application log contains a 2026-11-17 02:01 `RADAR_PRE_LEAK_64` WER report naming `Infliction.exe`; scanning the last 30 days for Application Error/WER/SideBySide events found no matching crash or DLL-load entry. Microsoft Q&A describes this WER event as a potential memory-leak notice, which is not proof that Infliction caused the system-wide CPU/thermal problem: https://learn.microsoft.com/en-us/answers/questions/3873924/radar-pre-leak-64. The event is separate from the DLL dialog and does not provide a measured leak size here.
- Follow-up checked the archived WER report locations and the event's attached temp paths; the report payloads are no longer present. The event therefore gives no retained memory-growth measurement or stack trace, so source-level attribution to an Infliction component is not possible from this evidence alone.
- Attempted a current-source Electron launch with `OLLAMA_HOST=http://127.0.0.1:1` to avoid local inference. Command execution was explicitly rejected by the environment policy (`blocked by policy`); follow-up process/listener inspection confirms no Infliction, Electron, or Ollama process and no listeners on 8377/11434 were started by the attempt. Do not route around this execution-policy rejection; GUI/runtime verification remains open.
- Read the existing `frontend/release/win-unpacked/resources/app.asar` entries with `@electron/asar` and compared to current sources: packaged `main.js` SHA-256 `b2b92814cea76b2ef555cc5d1ed601d5b4aa83b9732ebabcf3f81b6ca0eaa52b` vs source `665ca8a010007d431a5fe4521b111b4b3e79baf81c4ec559e98cd2526cfece23`; packaged `renderer/app.js` `20d1a71d427154090334f99627426f3974a1a8b35506eea4bf7fbdab2252d0cd` vs source `03745599d1c09925bd27794012e9e38d1ffab836671b0a6277b96e3c6dd8de36`. The packaged renderer still targets fixed `127.0.0.1:8377` from `file://`, confirming the fail-closed source fix has not reached the existing distribution. `package.json` includes `main.js` and `renderer/**/*`, so a successful fresh build should include the fix; no such build has run.
- Startup readiness audit found `/api/health` awaited `ollama.available()` (3-second timeout) although Electron only needs backend liveness; `loadBackend` polls every 400 ms, potentially overlapping slow checks. Health now returns backend state without contacting Ollama, while the renderer reads Ollama status from existing `/api/ollama/status`. Regression first failed because health called the mocked Ollama client; both backend and renderer regressions now pass. Latest full suites: 260 backend tests (12.078 seconds), 20 renderer tests (6.263 seconds), and JS syntax checks pass. Live startup timing still awaits permitted Electron execution.
- Provider latency audit found API-selected requests synchronously called `ollama.models()` before starting the selected API stream, adding up to Ollama's 5-second model-list timeout to the first-token path even on API success. The new regression failed because that discovery ran before the first API call. Local discovery is now deferred until the enabled API fallback chain has failed retryably; successful API streams skip it. All 17 provider tests pass. Full suites after the change: 261 backend tests (10.380 seconds), 20 renderer tests (6.173 seconds), Python compile passes. This verifies ordering only; actual provider first-token latency is still unmeasured without a configured live API.
- Added a failure-path regression: when every API candidate returns retryable errors and local model discovery also fails, the router preserves the last API error and does not emit a false local-switch message. Relevant router tests pass. Latest full verification: 262 backend tests (11.168 seconds), 20 renderer tests (6.097 seconds), and Python compilation passes.
- Re-ran six focused agent-work tests covering: announcement without a write remains explicitly open, a later forced pass can recover, empty-workspace excuses force a write-only pass, announcement and tool call in the same stream are both preserved, timed-out announcements get one compact retry, and repeated announcements after a read still resume. All six pass (0.522 seconds); no source change was needed from this audit.
- Knowledge retrieval regression: reproduced a Discord Bot source being injected for “Help me with my PC” because the keyword scorer counted the English filler word “with”. Added bilingual stopword filtering for query, content, and metadata terms plus a regression test. Existing cross-language paraphrase and semantic-search tests still pass. Verification: all 263 backend tests pass (11.371s), all 20 renderer tests pass (5.998s). Project-isolation, live-model quality, and packaged runtime gates remain open.
- Project/workspace isolation audit found `/api/chat` loaded history and knowledge by the requested project id but passed the global active `ws` to the Agent. Added a regression that fails if a request for project A is constructed with project B workspace; chat now resolves and validates the workspace stored with the requested project (missing path returns 409). Final verification after this fix: 264 backend tests pass (11.536s), 20 renderer tests pass (6.125s). Live Electron/provider trials and the stale desktop build remain open.
- Concurrent persistence audit: an 8-thread regression reproduced lost research updates plus a Windows `PermissionError` because all project writes shared one `.tmp` path. `ProjectStore` now synchronizes mutations with a reentrant lock and uses a unique same-directory temporary file before atomic replacement. A second regression checks concurrent chat-history and research writes preserve both. Final suites: 266 backend tests pass (11.935s), 20 renderer tests pass (6.197s).
- Workspace transition race: the renderer checked `state.busy` before awaiting an unsaved-tab confirmation, allowing a chat started during that await to overlap a drive/workspace change. Added a failing renderer regression, then rechecked state after confirmation and guarded chat sends during workspace/project transitions; project create/delete now apply the same guard around their mutations. Full verification: 266 backend tests pass (12.232s), 21 renderer tests pass (6.304s).
- Added a second transition regression with a deliberately held `/api/workspace` response: chat sends are rejected while the workspace API operation is in flight. Both race regressions pass; the full renderer suite now passes 22 tests (6.049s).
- Cancellation gate: beyond closing the stream iterator, added a test that cancels the actual async consumer task while the Agent is producing output. The backend cancellation/finally path persists both the incomplete assistant text and current user message before exit. Full suites now pass 267 backend tests (12.057s) and 22 renderer tests (6.246s).
- Workspace transition UX: a chat send attempted during an in-flight switch is now rejected with a visible “Bitte warte…” status instead of silently doing nothing. Regression confirms the message and no chat request; complete renderer suite passes 22 tests (6.070s). Backend remains at 267 passing tests from its latest full run.
- Fresh five-workflow orchestration recheck: 5/5 pass in 1.259s; scripted model tests remain distinct from live quality/latency and real EXE launch. Read-only runtime check still found no Ollama/API listener or environment API credentials, so no inference was started. Current npm audit: 11 vulnerabilities are confined to dev/build dependencies, while `npm audit --omit=dev` reports 0. Picomatch has no published patched release; `npm audit fix --force --dry-run` downgrades electron-builder 26.18.1 to 25.1.0 but still leaves 11 findings. Do not call the downgrade a fix; packaging/security gate remains open pending upstream or a verified alternate build-tool resolution.
- Provider secret audit found that a remote API could echo the Authorization key in an HTTP error body or SSE error message, which the chat surfaced unfiltered. A red regression first failed with the key present in the emitted error; provider-originated error text is now redacted in model-list, HTTP, SSE, and transport errors. Provider suite: 19 pass; complete backend suite: 268 pass (11.981s).
- Final renderer rerun after provider error redaction: 22/22 pass (6.067s). Latest cross-suite evidence: 268 backend and 22 renderer tests pass; runtime/API live tests and current packaged EXE verification remain outstanding.

- Gemini Free-Tier listing audit: `GET /models` exposes all Gemini models, including paid and non-chat endpoints; filtering previously accepted all of them despite the “kostenlose Stufe” preset. Added a red renderer regression that reproduced Pro and TTS IDs in the picker, then restricted Gemini choices to the currently verified `gemini-3.8-flash` Standard text-chat model and clarified account/quota/model-change limits in the UI. Google current pricing lists this model input/output as free on its Free Tier: https://ai.google.dev/gemini-api/docs/pricing. Renderer suite: 23/23 pass (6.17s). This curated list needs rechecking when Google changes its pricing/models; it does not guarantee every account or quota remains free.

- Provider persistence regression: eight concurrent `ProviderStore.save()` calls reproduced a shared `providers.tmp` `PermissionError` and a read-modify-write race. Added a failing concurrency test, then synchronized store reads/mutations and switched atomic writes to unique temp files with cleanup. Provider module: 20 tests pass; complete backend suite: 269 tests pass (11.014s).

- Internal-link path regression: deletion through an in-workspace directory junction resolved to and removed its target directory. A new test failed before the fix. `Workspace.resolve()` now checks lexical containment and rejects symlink/junction components before resolution; both internal-target preservation and existing external-junction protections pass. Full suites: 270 backend, 23 renderer; Python and JavaScript syntax checks pass.
