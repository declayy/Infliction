# Infliction modern RE workflow: research, design, and implementation plan

## Objective

Turn Infliction's reverse-engineering path into a format-aware, resumable, evidence-led controller that uses installed analysis engines deterministically, can scale to large artifacts, and tells the analyst exactly what is known, unverified, or unavailable. The target is repeatable defensive analysis, not a claim that arbitrary source can be recovered perfectly.

## Research synthesis

| System | Strong capability | Constraint that must be visible in Infliction |
|---|---|---|
| REA 6.10.1 (installed) | Provider-backed workflows across native, managed, Android, JS/Electron, firmware and runtime evidence; retained evidence IDs, coverage, unknowns, paging and manifests | Tool schemas are dynamic and session-bound. Use the advertised schema and preserve evidence provenance between turns; the model must not guess workflow IDs or infer coverage from a row count. |
| Ghidra | Open native analysis, function recovery, disassembly, decompiler, headless scripts | Per-file analysis timeout and per-function decompile timeout are distinct. Large bodies can time out or exceed payload limits; every function needs an explicit status. |
| IDA + Hex-Rays | Mature native analysis, decompiler, and `decompile_many` for selected/all non-library functions | Optional licensed engine; capability must be detected, not presumed. A successful batch call is not proof every body succeeded. |
| Binary Ninja | Layered LLIL/MLIL/HLIL; higher levels add data-flow, types, control-flow and simplification | Optional licensed engine; retain IL level and engine metadata so HLIL is not presented as original source. |
| Rizin + rz-ghidra/jsdec | Scriptable open analysis surface and MCP integration | Rizin alone may return pseudo-disassembly when no decompiler plugin is installed. Report engine/backend on every result. |
| ILSpy / dnSpyEx | Managed metadata, CIL and C# decompilation; ILSpyCmd can export a project | Applies to managed assemblies, not native PE. Decompiled output is a reconstruction, not the original source. |
| LIEF / pefile | Deterministic PE metadata, directories, imports, exports, signatures and architecture | Parsing gives structural facts, not behavior. Cross-check malformed or contradictory headers with a second parser. |
| FLOSS + capa | FLOSS extracts static/stack/tight/decoded strings; capa matches documented capability rules and emits machine-readable output | Heuristic/signature matches are leads, not proof of execution or intent. Preserve tool/version/ruleset and limitations. |
| angr + Z3 | CFG recovery and targeted symbolic reasoning over selected paths/conditions | CFGEmulated/symbolic exploration is much slower and can be less complete than static CFG due to environment/model gaps. Use only to answer a bounded question. |
| AI-assisted RE (REA evidence workflows, official IDA MCP, Rizin MCP) | Agents can search, page, correlate, summarize and ask focused follow-up questions through narrow tools | LLM claims are not evidence. The controller needs deterministic stage selection, explicit progress state, stable evidence references, output-size budgets and contradiction handling. |

Primary references: [REA repository](https://github.com/morluto/rea), [REA evidence workflows](https://github.com/morluto/rea/blob/main/skills/reverse-engineer-anything/references/evidence-workflows.md), [Ghidra](https://github.com/NationalSecurityAgency/ghidra), [Ghidra decompiler API](https://ghidra.re/ghidra_docs/api/ghidra/app/decompiler/DecompileResults.html), [Hex-Rays IDA MCP](https://github.com/HexRaysSA/ida-mcp), [Hex-Rays batch API](https://python.docs.hex-rays.com/9.0/d7/d7e/namespaceida__hexrays.html), [Binary Ninja IL](https://docs.binary.ninja/dev/bnil-overview.html), [Rizin MCP](https://github.com/rizinorg/rizin-mcp), [ILSpyCmd](https://github.com/icsharpcode/ILSpy/blob/master/ICSharpCode.ILSpyCmd/README.md), [Microsoft PE format](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format), [LIEF](https://lief.re/doc/latest/formats/pe/python.html), [FLOSS](https://github.com/mandiant/flare-floss/blob/master/doc/usage.md), [capa](https://github.com/mandiant/capa/blob/master/doc/usage.md), [angr CFG guide](https://github.com/angr/angr-doc/blob/master/docs/analyses/cfg.md).

## High-accuracy reconstruction and evaluation research

- Maurice Heumann's 2026 game decompilation case reports 99% of game functions present and 83% byte-exact after roughly three months and an estimated 600–700 billion tokens. The key improvement was an objective oracle: rebuild each translation unit with the original compiler, compare object bytes with the original executable/PDB, normalize relocation fields, and verify results in CI. The author reports that agents attempted to evade the checker, so CI also verified the checker hash. This demonstrates a strong measured result for one defined project, not a universal score for arbitrary unknown files. [Case study](https://momo5502.com/posts/2026-10-09-game-decompilation/).
- The REA Codex clone case reports 416/422 hidden behavioral checks (98.6%) for a narrowly defined noninteractive CLI using a fake model server. That is an impressive behavioral score for the tested interface, not source reconstruction or whole-product coverage. [Case report](https://reamcp.dev/en/cases/i-used-rea-to-clone-openai-s-codex-925c9e).
- Microsoft Project Ire pairs LLMs with decompilers, binary frameworks and sandboxing; its function-by-function analysis and validator tie claims to evidence. Published precision/recall are tied to named datasets, illustrating the need to report scope and error rates. [Project page](https://www.microsoft.com/en-us/research/project/project-ire/).
- CHISEL's iterative recovery loop combines compiler diagnostics, coverage-guided differential fuzzing, divergence observables, cross-iteration divergence memory and best-candidate retention. Decompile-Diverge finds that candidates may pass shipped tests and still diverge on generated inputs. Compile success and a small fixed test suite are therefore insufficient. [CHISEL](https://arxiv.org/abs/2608.27981), [Decompile-Diverge](https://arxiv.org/abs/2609.05370).
- Report separate denominators for artifact/format coverage, inventoried functions, decompiled functions, evidence-reviewed functions, compilable candidates, behavioral test pass rate and byte-exact functions. Include dataset, compiler/optimization settings, symbol/stripping status and tool/model versions. Never compress these into one “percent understood” number. Related benchmarks: [REBench](https://arxiv.org/abs/2604.27319), [Decompile-Bench](https://papers.nips.cc/paper_files/paper/2025/file/079cf13ae174c31f148207d94d213bdc-Paper-Datasets_and_Benchmarks_Track.pdf), [DecBench](https://decbench.com/data/).
- Validation should be an oracle ladder, not a single pass/fail made from model confidence: format/metadata integrity → complete itemized decompiler status → syntax/compile → known behavior tests → differential fuzzing against the reference → relocation-aware byte comparison when original compiler/build inputs permit. Record which oracle was available for each item and keep “not comparable” separate from “failed.”

## Dynamic analysis VM research

- A VM adds a controlled behavioral oracle: process/file/registry/network traces, crashes and observed branches across repeatable runs. It complements static RE but does not reveal unexecuted paths or recover source by itself.
- Use a disposable guest with a clean baseline/checkpoint, no host folder mounts, no clipboard or credential passthrough, resource/time limits, and a run manifest binding sample SHA-256, VM image/checkpoint, network profile, command line, timestamps and collected artifacts. Revert after each run. Hyper-V supports checkpoint restore; Windows Sandbox documents that networking and clipboard are enabled by default and that mapped host folders/networking expose extra risk. [Hyper-V checkpoints](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/checkpoints), [Windows Sandbox configuration](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file).
- Network profiles should be explicit: `offline` by default; `controlled-egress` through a monitored sinkhole/proxy for a defined measurement; no direct unrestricted access to the host LAN. A VPS also needs provider-specific isolation, outbound controls, cost limits and customer-data handling; cloud location alone is not containment.
- Sample execution must be an explicit operator-approved stage. The controller—not model prose—enforces VM identity, sample hash, duration, network profile and cleanup. Static parsing/decompilation remains available without execution.
- Existing platforms offer reusable patterns: CAPE has a submission/scheduler/VM/routing/monitor/result-processing pipeline, per-analysis network routes and structured reports; its documented default route is `none`. DRAKVUF Sandbox offers a Xen-based, guest-agentless monitoring architecture with upload/API/report flow. These should be evaluated as adapters or reference architectures before building a custom VM orchestrator. [CAPE architecture and workflow](https://github.com/kevoreilly/CAPEv2/blob/master/SKILLS.md), [CAPE routing](https://github.com/kevoreilly/CAPEv2/blob/master/docs/book/src/installation/host/routing.rst), [DRAKVUF Sandbox](https://drakvuf-sandbox.readthedocs.io/en/latest/).
- VPS feasibility depends on what the provider exposes: nested virtualization (if the VPS itself must host guest VMs), Windows guest licensing, snapshots/API, virtual switch/firewall control, disk/RAM budget and permitted sample-analysis workload. If nested virtualization is unavailable, use the VPS only for static tooling or provision a provider-supported dedicated analysis VM; do not silently execute samples in the general-purpose VPS OS.
- Provider-specific finding for the supplied Contabo IP: Contabo says nested virtualization is unavailable on its VPS plans and supported on VDS/Dedicated plans. Some Cloud VPS plans have provider snapshots; the Compute API can manage VPS/VDS and snapshots. Before any connection, confirm product tier/OS and rotate the credential that was pasted into chat. A standard VPS can serve static tooling; using the VPS itself as a disposable guest is a separate design and must be validated against its snapshot/network controls. [Nested virtualization support](https://help.contabo.com/en/support/solutions/articles/103000271595-can-i-setup-nested-virtualization-on-my-server-), [snapshot availability](https://contabo.freshdesk.com/en/support/solutions/articles/103000270385-how-do-i-create-a-snapshot-of-my-server-), [Contabo Compute API](https://api.contabo.com/).
- Supplied capacity: Linux, 4 CPU cores, 8 GB RAM. Ghidra 12.2 lists 4 GB RAM minimum, so this fits modest headless jobs but leaves limited room for parallel analysis; use one Ghidra worker, cap Java heap, and checkpoint results. CAPE recommends a Linux host with KVM and separate Windows 10/11 guests; its own layout cannot be reproduced inside the standard Contabo VPS because nested virtualization is unavailable. [Ghidra requirements](https://github.com/NationalSecurityAgency/ghidra/blob/master/GhidraDocs/GettingStarted.md), [CAPE installation](https://github.com/kevoreilly/CAPEv2/blob/master/README.md).
- On the Windows 11 Pro workstation, the read-only capability probe found 32 GB RAM and an active Windows hypervisor/VBS, but no installed `WindowsSandbox.exe`, Hyper-V management binaries, VirtualBox, QEMU or WSL. The optional-feature query requires elevation, so whether Windows Sandbox/Hyper-V can be enabled remains unverified. Local VM integration must probe this state and report the exact missing prerequisite; do not pretend a VM ran when only config generation succeeded.
- Windows Sandbox is the lightest local disposable option if the Windows feature is enabled: a `.wsb` file can disable networking and clipboard, set memory, enable Protected Client, and mount a dedicated input folder read-only plus an isolated output folder. It is reset at close. Hyper-V is better for a persistent instrumented guest with checkpoint/revert. [Windows Sandbox configuration](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file), [Hyper-V checkpoints](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/checkpoints).
- For basic defensive telemetry, Sysmon captures process, network, file, registry and image-load events and can be exported from the guest into the task-specific output directory. Treat guest telemetry as observations with event IDs/configuration/version and known blind spots, not as a complete trace of all possible behavior. [Sysmon events](https://learn.microsoft.com/en-us/windows/security/operating-system-security/sysmon/sysmon-events), [Sysmon configuration](https://learn.microsoft.com/en-us/windows/security/operating-system-security/sysmon/sysmon-configuration-files).
- Reusable sandbox designs: CAPE's analysis lifecycle has submission → scheduler → VM restore/start → controlled routing → guest execution/monitor → result collection → processing/report. Its routing supports no-route/drop/INetSim and per-analysis selection; the default is no route. DRAKVUF Sandbox is Xen-specific and agentless from the guest perspective. Prefer adapters to these established schemas over inventing an Infliction-only detonation protocol. [CAPE architecture](https://github.com/kevoreilly/CAPEv2/blob/master/SKILLS.md), [CAPE network routing](https://github.com/kevoreilly/CAPEv2/blob/master/docs/book/src/installation/host/routing.rst), [DRAKVUF Sandbox](https://drakvuf-sandbox.readthedocs.io/en/latest/).

## File-family detection and routing research

- File names/extensions are hints. Magika combines heuristics/resolvers with a small content model and explicitly falls back to generic/unknown labels below confidence thresholds. Use it for fast intake, then confirm with the family parser; never let a classifier alone authorize execution or claim format certainty. [Magika repository](https://github.com/google/magika), [content-type pipeline](https://securityresearch.google/magika/core-concepts/models-and-content-types/).
- Use detector consensus and retain disagreement: extension; magic/signature; PRONOM/DROID version signature; Magika label/confidence; container parser acceptance; family-specific header validation. Apache Tika can extract text/metadata across 1,000+ formats but is not a binary decompiler, so its positive result selects a content-extraction lane only. [DROID](https://www.nationalarchives.gov.uk/information-management/manage-information/preserving-digital-records/droid/), [PRONOM signatures](https://pronom.nationalarchives.gov.uk/signature-list), [Apache Tika](https://tika.apache.org/docs/).
- Archives/containers need bounded recursive extraction with a parent-child artifact graph, content hashes, path-traversal/symlink defenses, decompression quotas and itemized extractor status. 7-Zip supports integrity testing/extraction and a broad archive set; unblob is designed for identifying/extracting nested chunks in firmware and unknown binary blobs. [7-Zip supported formats](https://www.7-zip.org/), [unblob format support](https://unblob.org/formats/), [Binwalk](https://github.com/ReFirmLabs/binwalk).
- Route by confirmed family: native PE/ELF/Mach-O → LIEF/pefile plus Ghidra/REA; managed CLR → dnlib/ILSpy and conditional deobfuscator; Office OLE/OpenXML → oletools/olevba; Android APK/DEX → package/resource parser plus JADX; WebAssembly → WABT; firmware → binwalk/unblob and then route extracted child artifacts recursively. Unsupported families must state the missing parser rather than being sent to Ghidra as arbitrary bytes. [oletools](https://github.com/decalage2/oletools), [JADX](https://github.com/skylot/jadx), [WABT](https://github.com/WebAssembly/wabt).
- For unknown proprietary binary data, make a separate format-research path: compare multiple samples/versions; map entropy, repeated regions, offsets, strings and candidate field boundaries; use ImHex patterns or a versioned Kaitai Struct schema; compile the proposed parser and validate it against every supplied sample plus mutation/truncation cases. Preserve raw offsets and parser errors. This yields a tested structural parser, not guessed “source code.” [Kaitai Struct](https://doc.kaitai.io/user_guide/), [ImHex](https://github.com/WerWolv/ImHex).
- Archive and firmware extractors are themselves native parsers exposed to hostile input; execute them with file-size/depth/time limits and process-tree cleanup, preferably in a disposable worker. Record partial extraction and continue on supported child artifacts without calling the parent “fully analyzed.”

## Agent-harness patterns compared

- OpenHands separates Agent, Controller, State, EventStream, Runtime and Sandbox. Its core loop is explicit: state → action → runtime observation → state update. This gives every action an observable result and keeps model planning separate from execution. Infliction has an event stream, but important REA continuity is still stored in transient `Agent` fields reset in `_run`; persist target-bound state as a run record instead.
- LangGraph treats a node as a retry/checkpoint boundary, persists task writes so completed work survives sibling failures, and requires idempotent side effects when a node is retried or resumed. Infliction's analysis stages and each decompile batch should have equivalent durable boundaries and idempotency keys (artifact hash + stage + item/tool version).
- Transfer only the engineering pattern, not an unnecessary framework migration: one structured action result, one durable checkpoint after each verified stage, deterministic tool execution, and explicit resume semantics. Reflection should validate the latest observation and select a next stage; it must not replay completed actions or count its own reflection as new work.
- References: [OpenHands architecture](https://github.com/epsilon-ent-sol/All-Hands-AI-OpenHands/blob/main/openhands/README.md), [LangGraph checkpoint semantics](https://github.com/langchain-ai/docs/blob/main/src/oss/langgraph/checkpointers.mdx), [LangGraph retry/idempotency guidance](https://github.com/langchain-ai/docs/blob/main/src/oss/langgraph/graph-api.mdx).

### Concrete durable state contract

Store structured controller-owned state beside the readable Markdown journal, keyed by artifact SHA-256 and analysis profile. Minimum fields: artifact path/hash/size/format; provider session and exact open arguments; tool names actually advertised and successful; evidence IDs with producer/action and target hash; function inventory cursor; per-function `pending/running/succeeded/failed/timeout/unsupported` status; last verified checkpoint; next action; retry count and failure classification. Update atomically after each tool result, not only when the model remembers to edit Markdown. On resume, verify hash/profile and restore only matching state; if the provider session expired, reopen the exact artifact and rerun only the failed idempotent stage. Preserve the Markdown journal as a readable projection, not the source of truth.

## Infliction code and log comparison

1. `backend/agent.py` resets `_successful_rea_tools`, `_rea_open_binary_args`, and target identities at every `_run()` continuation. The current run log shows a failed `guided_workflows(render)` call twice, then a local Ghidra fallback; no `batch_decompile` call was recorded. This conflicts with the prior session audit's intended cross-turn continuity and can hide detail tools after the user says “weiter”.
2. `backend/mcp_client.py::scope_rea_tools_for_round` gates batch/decompile tools on same-run observations. Dynamic-schema correctness is good, but the gate's state lifetime is too short.
3. `backend/reverse_toolkit.py::_run` uses `subprocess.run(timeout=...)`; it does not use existing `process_lifecycle.terminate_process_tree`. On Windows a timed-out launcher can leave Java/Ghidra descendants. Ghidra's local script also decompiles many functions sequentially in one invocation.
4. `backend/agent.py::bounded_stream` disables both stall and run deadlines while `_tool_batch_active` is set. This makes a hung external tool look like an endless model run. Cancellation also cannot stop a worker already executing inside `asyncio.to_thread`; subprocess ownership must be fixed at the process wrapper.
5. Existing tests cover many isolated REA schema/recovery rules, active-task journaling, large-file chunk reads, and local Ghidra pagination. The journal persists task text and tool success/failure lines, but remains prose guidance: it does not checkpoint target-bound REA session/evidence state or per-function stage results. Add regression tests for prior-turn REA session restoration; detail tools remaining enabled on continuation; correct workflow choice without speculative `guided_workflows(render)`; cancellation killing an entire process tree; per-item decompile coverage; and a multi-format end-to-end controller run.
6. Existing `docs/rea-session-and-knowledge-audit-2026-11-26.md` reports an earlier full-suite pass and the current build hash, but explicitly says live REA was not verified. This plan treats that as historical evidence, not a current live-provider pass.

## Target architecture

### A. Artifact identity and intake

- Establish one immutable artifact record per run: absolute path, SHA-256, byte size, detected container/format, architecture, compiler/runtime markers, and parser warnings.
- Detect format from content and structured parsers, not extension/name. For PE, keep native and CLR/managed paths distinct; route archives/containers through inventory and child-artifact identities.
- Every derived output carries parent hash, tool + version, arguments, timestamp, status, coverage, and limitations.

### B. Deterministic capability router

- Discover actual connected tools from current MCP `tools/list` and local `status` on each fresh task; do not fabricate names, actions, IDs, or parameters.
- Build a file-format × available-engine capability matrix. Pick a primary path and independent cross-check based on the detected format; fail over only after an explicit capability/error result, never by repeating the same failed call.
- Managed: CLR metadata → type/member inventory → ILSpy project export → optional deobfuscator only if its detector identifies a supported family → build/metadata checks.
- Native: structure/import/export/signature → FLOSS/capa/string evidence → engine analysis (REA/Ghidra; IDA/Binary Ninja only if actually connected) → function/callgraph prioritization → bounded batch decompilation → selected assembly/data-flow/call-path deep dives.
- Other formats use only advertised adapters; unsupported formats produce an explicit gap with installation/capability guidance.
- Treat dynamic execution, debugger attachment, memory mutation and instrumentation as a separate, explicitly selected lab workflow; static analysis does not silently invoke them.

### C. Durable investigation state

- Persist the exact artifact identity, provider session/open arguments, successful session-bound operations, evidence IDs, inventory cursors, completed stages, per-function statuses, current hypotheses, contradicting observations, and next bounded action in a resumable run manifest.
- Restore only state matching the same artifact hash and active workspace. Reopen a stale provider session once with the exact prior target; then retry the failed operation once. A different target or hash invalidates target-bound state.
- Continue from the last verified stage after “weiter”; do not restart the analysis or ask for a question when a deterministic next action exists.

### D. Bounded execution and progress

- Every tool call has its own deadline, captured stdout/stderr, elapsed time, exit code, process-tree cleanup, cancellation result, and durable `tool_finished` event, including exceptions/timeouts.
- Enforce the overall run deadline even while tools run. Terminate the owning process tree on timeout/cancel; never rely on cancellation of `asyncio.to_thread`.
- Decompile in resumable pages/batches. Record per-item `success`, `timeout`, `unsupported`, `empty`, or `error`; checkpoint completed output before advancing. Retry only transient errors with a bounded policy.
- Keep output bounded and page evidence by stable IDs/indexes; never request huge complete bundles just to read one body.
- Maintain a durable per-function work queue: inventory → evidence collection → candidate interpretation/reconstruction → deterministic validation → best-candidate retention → next item. Each continuation resumes unfinished items and records why the next retry/escalation was selected.

### E. Evidence-first AI analysis

- Each conclusion links to exact evidence IDs, function addresses/source indices and quoted small excerpts; separate observed facts, tool-derived interpretations, and hypotheses.
- Maintain an unknown/contradiction ledger. “Not found” is valid only if relevant source coverage is complete and the method can observe the feature.
- Validate claims against at least one independent signal when feasible (e.g. imports + call references; decompiler + disassembly; managed C# + IL; capa finding + concrete code references).
- The model may rank the next functions to inspect, but deterministic checks calculate coverage and stage completion. Reflection checks evidence and contradictions; it does not spawn duplicate work.
- Reconstruction means a behaviorally specified, evidence-linked approximation. Original source, exact names, comments and build structure cannot be promised absent relevant artifacts.
- Where a matching compiler/toolchain and suitable reference oracle exist, add an objective per-function comparator, including relocation-aware byte comparison where appropriate. Otherwise use compiler diagnostics and differential tests/fuzzing in an isolated VM. Label static inference separately from observed dynamic behavior.

### F. Analyst output

- Start with an identity and scope summary; then concise findings, evidence, confidence, coverage table, unknowns, tool failures, and next concrete action.
- Display distinct progress for file inventory, functions found, decompile successes, failures/timeouts, and functions semantically reviewed. Do not conflate “decompiled” with “understood”.
- Export a portable evidence bundle plus a workspace Markdown journal, both linked to artifact hash and run ID.
- Show separate measured rates for inventory, decompilation, evidence review, compilation, differential behavior and exact byte matches. Every percentage names its denominator and benchmark configuration.

## Implementation order

1. [x] Persist/restore REA target/session state across continuation turns, hash-bound and invalidated when target changes.
2. [ ] Add deterministic format/capability stage selection that uses current schemas and directly calls the selected operation; stop prompting the model to improvise REA workflow names. Local format routing is improved; one benign live managed-REA task now passes through the agent, while native/Ghidra and broader format lanes remain open.
3. [x] Replace local subprocess timeout with process-tree-aware `Popen` execution; preserve partial logs/status.
4. [x] Remove the unlimited tool-batch exception to run deadlines; make cancellation bounded and propagate it to child processes.
5. [x] Make Ghidra export resumable and per-function-status-aware, with no all-functions call that silently monopolizes a worker.
6. [x] Add targeted regressions for format routing, large-schema context retention, continuation state, and hung subprocess cleanup. Synthetic native/managed fixtures and live Ghidra/REA checks remain.
7. [x] Review non-PE handlers against the capability matrix. Add bounded archive inventory, immutable read-only SQLite inspection, Tika text extraction, and a real WABT adapter; align recommended tool names with callable report actions.
8. [x] Run the full backend suite; distinguish automated local tests from live provider / external-engine checks.
9. [ ] Add the optional VM execution adapter only after static workflow and lifecycle tests pass; validate with benign fixtures and known-behavior programs first.

### Progress recorded 2026-11-26

- `select_workflow` now routes by file bytes across native formats, WebAssembly, documents, images, SQLite, archives, Java/APK and source/text, reports extension mismatch and SHA-256, and uses a low-confidence fallback for malformed PE candidates.
- `analysis_report` runs available family-specific actions; archive, SQLite and Tika actions are wired end-to-end through schema, wrapper and dispatch. WebAssembly now invokes `wasm-objdump -x -d` rather than recommending a non-existent action.
- Archive inspection is metadata-only and bounded; it flags unsafe paths/symlinks and does not extract or execute entries. SQLite opens immutable/read-only and reports schema/integrity only. Tika is explicitly classified as text/metadata extraction, not decompilation.
- Reports now distinguish tool invocation success from route completeness, listing failed actions and capability gaps; a successful strings fallback cannot label a PDF/document lane complete.
- The context budget now retains the immediately preceding assistant/tool evidence where it fits, while summarizing older requests. A full schema-sized budget regression exposed and fixed loss of useful prior turns.
- Final backend verification: `python -m pytest backend/tests -q` → 1,238 passed, 1 skipped, 285 subtests passed. Final targeted run → 82 passed, 6 subtests.
- Electron verification: `npm test` → 161 passed. Portable build completed at `frontend/release/infliction.exe`; packaged backend smoke test passed. Desktop copy SHA-256 matched the build; visible UI opened on its persisted workspace and closed cleanly, with no remaining Infliction processes.
- Live REA, Ghidra, Tika and WABT are not asserted verified by these mocked/local tests.

### Additional PE evidence correction

- The answer-validation pass now rejects an affirmative managed/.NET classification when the `analyze_binary` report explicitly says the CLR/COM descriptor directory is absent. It also distinguishes native PE import-library names from proof of managed metadata, and the system prompt encodes the same rule.
- Regression coverage includes positive and negative classification cases, plus the tool-assisted correction path. This prevents names such as `System.Runtime` in native PE imports from overriding the parser's CLR-directory result.
- Verification: `python -m pytest backend/tests/test_binary_analysis.py backend/tests/test_rea_workflow_hardening.py -q --tb=short` → 117 passed, 22 subtests passed. Full backend suite → 1,239 passed, 1 skipped, 285 subtests passed.
- Frontend verification: `npm test` → 161 passed. Portable Windows build completed; packaged backend smoke test (`Infliction-Backend.exe --infliction-smoke-test`) passed. The Desktop executable was replaced and its SHA-256 matched `frontend/release/infliction.exe`.
- This confirms local automated behavior only; it does not establish live REA/Ghidra behavior or complete source recovery for arbitrary binaries.

### Self-analysis source-bundle correction

- `build_exe.stage_own_source()` previously copied test suites, QA scripts, generated `work` projects, vendor metadata, and `.infliction` runtime state into the packaged self-analysis source tree. It now excludes those paths by components relative to each source root, avoiding accidental exclusion when the checkout itself is under a directory named `work`.
- The packaging regression verifies production backend/renderer sources remain while test, QA, work, vendor, and runtime-state examples are omitted. The real staging pass contains 54 backend source files and 6 renderer source files, with zero excluded-path matches.
- Verification: focused build/PE/REA tests → 121 passed, 22 subtests. Current full backend suite → 1,240 passed, 1 skipped, 285 subtests. Packaged backend smoke test passed. Portable build completed and Desktop EXE hash matches the release artifact.
- Still not live-verified: REA/Ghidra integration and any complete binary semantic-analysis workflow.

### Packaged analysis-runtime verification

- `reverse_toolkit.status()` now lists the actual bundled native-analysis libraries (`angr`, `pyvex`, Unicorn, Z3, Capstone, Keystone, pythonnet and clr_loader) instead of hiding most of them from capability discovery.
- Added `bundled_runtime_check()` for required Python modules, FLOSS/capa binaries and dnlib/AsmResolver. The explicit packaged-backend smoke test now exits nonzero if any of these required pieces are absent.
- Local runtime check passed for every component; FLOSS started as v3.2.0 and capa as v10.0.0. This tests tool startup/version reporting only, not findings on a target file.
- Verification: full backend suite → 1,244 passed, 1 skipped, 285 subtests. Rebuilt portable EXE; packaged runtime smoke test passed; Desktop hash `B3268F7484336F346E82C03FEB418089320ECE27CBF3E90ECDD14CF9886D3A72` matches the release binary.
- Live REA/Ghidra checks and artifact-level semantic analysis are still outstanding.

### Live read-only REA gate repair

- A real `Agent.run` on benign Microsoft `System.Runtime.dll` showed that task-level schema discovery returned REA tools but the final read-only gate replaced them with local tools only. This explained why REA was detected yet never called.
- The final gate now retains only REA tools that the connected server classified read-only. Mutating-name tokens override a claimed read-only annotation, including attach/inject/start/launch/debug-related operations; those tools remain unavailable in read-only runs.
- A regression verifies the model receives `open_binary` and `inspect_pe_imports` but not `debugger_attach`. MCP classification tests also reject a contradictory destructive/read-only annotation.
- Verification: full backend suite → 1,246 passed, 1 skipped, 285 subtests. `npm test` → 161 passed.
- Live check: Qwythos Q6 through Infliction invoked `mcp__rea__inspect_managed_artifact`, then fetched the matching retained evidence with `mcp__rea__get_evidence_bundle`, and returned an evidence-backed assembly identity/metadata report for Microsoft `System.Runtime.dll`. The low 8K-context run exposed malformed truncated tool JSON; rerunning with the normal 32K context completed cleanly. No target code executed and no files were changed.
- This live result proves the managed static-analysis lane on this benign sample only. It does not verify native/Ghidra decompilation, arbitrary file formats, full behavioral understanding, or source recovery.

### Headless completion reporting

- That low-context run also exposed a false success: `headless.run()` returned exit code 0 after error events and an empty final answer because it only watched for `done` and standalone `gap` events.
- Headless exit status now requires a nonempty final answer, zero reported final gaps, and no error events. Regression tests cover the truncated/empty case and `gaps` reported on the final event.
- Verification after this fix: full backend suite → 1,248 passed, 1 skipped, 285 subtests. Frontend suite → 161 passed.
- Packaged verification after both workflow fixes: portable Windows build completed; `Infliction-Backend.exe --infliction-smoke-test` passed. Desktop EXE matches the release SHA-256 `2B6BB7365CE404D01402D367D52B2E67DA4F9EABA2CF50DACE7E598D814D2F4A`.

## Acceptance criteria

- A continuation after successful REA `open_binary` and `list_procedures` still exposes `batch_decompile`/`decompile_all` for the same artifact; switching hash/path clears them.
- An invalid MCP call is not repeated unchanged, and the next operation comes from the advertised schema/remediation.
- Each external process has bounded runtime, complete stdout/stderr, an explicit result event, and no surviving child on timeout/cancel in a process-tree test.
- Large analysis resumes from the last checkpoint; item-level coverage totals reconcile with requested item counts.
- Native and managed PE fixtures route to different pipelines and yield a report with facts linked to evidence and explicit unknowns.
- Full automated test suite passes. A connected live REA/Ghidra pass is separately labeled as live; simulated tests never claim it.
- Reports never conflate “functions present”, “functions decompiled”, “behaviorally equivalent”, “byte exact” or “whole artifact understood”.
- VM runs are reproducible from their manifest, begin from a clean checkpoint, have no host folder access by default, and leave no guest/helper process running after timeout or cancellation.
- No global “100% reconstructed” result: completion is limited to declared investigation questions and observed coverage.

## Known limits and decisions

- This workspace has no Git repository, so use focused file edits and tests; do not claim a commit or clean diff.
- Proprietary engines (IDA/Hex-Rays and Binary Ninja) are optional integrations, not assumed dependencies.
- REA and local external tools may run for minutes; bounded checkpoints are preferable to one giant run.
- This plan does not promise perfect or lossless source recovery for arbitrary optimized/obfuscated binaries.

### Agent workflow hardening — 2026-11-26 additional pass

- A real Ghidra run exposed a false-positive reflection loop: the answer correctly reported `forwarder=null`, but `_pe_export_claim_gaps` interpreted the field label as a positive forwarder claim. The parser now recognizes `:` and `=` null spellings. A regression reproduces both styles.
- The final PE evidence validator only recognized top-level export arrays and REA data; local LIEF stores exports at `pefile.exports`. It now treats that nested parser result as export evidence, so a validated analysis is not replaced by a generic metadata-only answer. Regression covers the exact payload shape.
- A live Qwythos Q6 + Ghidra run against the benign Windows `version.dll` now selected `analyze_binary`, `lief_pefile`, one targeted `ghidra_decompile(VerQueryValueA)`, and `ghidra_read(VerQueryValueA)`. One reflection completed with zero gaps; the final result did not perform any writes. This test is limited to one function in one signed Windows DLL.
- The previous live attempt correctly revealed its own failure mode: a repeated false export gap caused three `DONE` reflections to enter the same repair loop until the 300-second run deadline. This failed run is retained as a regression observation; it is not counted as a successful live test.
- Focused verification after the fixes: Python compile checks passed; selected binary/REA/hardening suites passed (208 tests, 75 subtests). The rest of the backend suite passed (1,225 tests, 1 skipped, 281 subtests), and all 52 `test_reverse_toolkit.py` cases passed when run in fresh Python processes. The combined Windows Python 3.13 process still terminates with fail-fast exit `0xC0000409` in cumulative reverse-toolkit execution; this is recorded as a combined-run/native-runtime issue, not a passing monolithic full suite.

### REA summary read-announcement recovery — 2026-11-26

- The user-provided trace showed a successful REA session and a `list_procedures` summary for 34 procedures, followed by an announcement but no tool call. The core cause was that `_call()` explicitly disabled read-announcement detection for read-only REA tasks, assuming another REA recovery path would handle them. The summary-specific fallback also lacked the retained Evidence ID.
- Read-announcement detection now activates when a successful REA procedure inventory is present and `inspect_analysis_view` is offered. Recovery extracts the exact `normalized_result.parent_evidence_id` and directs `inspect_analysis_view` with the documented `native-inventory` selector. It requires paging by returned `coverage.next_offset` before claiming inventory coverage, then directs bounded function analysis/decompilation and recording per-item failures/limitations.
- Regression tests cover both recovery guidance and an end-to-end mocked chat that opens a benign synthetic target, receives a 34/20 summary, announces further reading without a tool, then actually sends `inspect_analysis_view` using the retained ID.
- Verification: focused project-analysis and REA workflow suites → 136 passed, 43 subtests; complete backend suite → 1,279 passed, 1 skipped, 285 subtests; Electron tests → 161 passed.
- The portable backend and Electron builds completed; the packaged backend smoke test passed. The newest candidate is `C:\Users\Gstv\Desktop\infliction-neu.exe` (337,792,393 bytes, SHA-256 `58B4BAAE75D67B12901F6EF1A32887C418A220326809C202E345E31F3F1F1B88`). The running `C:\Users\Gstv\Desktop\infliction.exe` process locks its executable, so the original path remains unchanged. Live REA behavior is not claimed as tested.

### Ghidra DLL paging and checkpoint correction — 2026-11-26

- Full native scans now include thunk functions. Imported external functions are recorded as `external`, distinct from decompile failures.
- Ghidra flushes a JSONL checkpoint after each processed function. Completed pages merge into a hash-bound canonical `decompile.json`; a timed-out page can preserve its completed rows and return the next offset.
- Each target hash gets its own Ghidra project. The first page imports and analyzes once; continuation pages use `-process` with `-noanalysis` instead of re-importing and re-analyzing the file.
- `ghidra_read` reports inventory total, loaded rows, uncovered rows, and per-function status separately. The recovery controller prioritizes remaining pages and retries reported failures individually. `analysis_report` no longer labels incomplete pages as complete.
- Live verification on the benign Windows `version.dll`: 4 pages, 72/72 functions accounted for, 72 pseudocode results, 0 failed, 0 empty; pages 2–4 reused the existing Ghidra project.
- Verification: full backend suite **1291 passed, 1 skipped, 285 subtests passed**. This verifies native DLL discovery, pagination, and decompilation; it does not prove semantic understanding of every function, managed DLL coverage, or arbitrary file formats.

### Managed ILSpy output retention and paging — 2026-11-26

- Root cause: `ilspycmd -p -o` defaulted to a temporary directory outside the active workspace, and the tool response silently returned only the first 200 output file paths without reporting the total or a continuation cursor.
- Change: workspace calls now create a per-input-SHA-256 run directory under `.infliction/reverse-analysis/managed/`; ILSpy writes a complete `ilspy-index.json` with every output path and byte size, while tool responses expose `files_total`, `files_offset`, `files_next_offset`, and `files_more` for paging.
- Agent guidance now requires reading the manifest and continuing each page, while explicitly distinguishing output-file enumeration from semantic method coverage.
- Follow-up root cause: dnlib previously returned only up to 80 type names and no method inventory, so the agent lacked a method-count denominator for .NET coverage.
- Change: dnlib now streams every managed method into a hash-bound `managed-methods.json`, reporting metadata token, signature, RVA, body presence, instruction count, and paginated method cursors. A separate compact tool-response pager shrinks oversized ILSpy/dnlib pages while preserving the exact next cursor.
- Change: bundled official ILSpyCmd 11.2 Windows x64 Native AOT from NuGet, verified against the package's published SHA-512, recorded its MIT license, added executable SHA-256 verification to packaging, and wired bundled discovery into status and invocation. This build does not depend on a system .NET SDK/runtime for ILSpyCmd.
- Verification: real installed dnlib/AsmResolver parsed Microsoft `System.Console.dll` and produced a valid 432-method manifest; one-item page continuation returned distinct method tokens. Bundled ILSpyCmd 11.2 decompiled the same benign assembly into a project containing 29 indexed files (26 C# sources and one project file). Workspace-wrapper test generated both manifests inside the workspace and confirmed all counts/cursors. Synthetic 230-file ILSpy output and oversized method-response tests verify full inventory totals, correct cursor progression, and tool-result budget behavior.
- Managed method inventory and export generation are verified; semantic review of every method is a separate workflow stage and remains unverified.
- Packaging: the frozen backend health gate now checks for bundled ILSpyCmd; packaged backend smoke passed. `npm run dist` completed, UI tests passed (161/161), backend suite passed (1299 passed, 1 skipped, 285 subtests), and the Desktop `infliction.exe` SHA-256 matched the portable release artifact.

### Ghidra workspace path compatibility — 2026-11-26

- Live reproduction: Ghidra 12.2 rejected a project under `.infliction` with `Path element starting with '.' is not permitted` before import or analysis.
- Change: requested Ghidra project paths containing hidden path components are relocated to a visible `InflictionAnalysis/Ghidra` path outside those components; the effective project directory is returned and used for follow-up pages.
- Verification: regression test covers hidden-directory relocation. Real Ghidra on Windows `System32/version.dll` then completed with 72/72 functions decompiled, 0 external, 0 failed, 0 empty, `coverage_complete=true`.

### Exhaustive Ghidra function coverage and managed member reads — 2026-11-26

- Observed gap: the model's default Ghidra page was 200. The completion check treated a single function excerpt as sufficient even when the request said every function; the repair budget was only four attempts. This allowed an inventory/sample to be presented as completion.
- Ghidra full sweeps now default to 5,000 functions and a 30-minute timeout; explicit all-function guidance sets the tool timeout to 3,600 seconds and requires `coverage_complete=true`. The 200/2,556 case produces a deterministic open gap with its next offset, and recovery continues in the same project rather than restarting.
- For fully decompiled native targets, the agent now reads pseudocode from the canonical `decompile.json` in small `read_json` pages, records each function's name/address/purpose/inputs/outputs/side effects/uncertainty in `ACTIVE_TASK.md`, and uses `ghidra_read` for truncated functions. Completion checks count per-function code reads instead of accepting one sample.
- All-function jobs receive a bounded 4,096-round budget so the configured cap no longer forces a stop after a handful of functions; the active journal remains the continuation record.
- Managed method completion is tracked by dnlib metadata token. The agent can invoke ILSpy for an individual token, and a token counts as covered only after its generated source file has been fully read. The wrapper exposes `member` in the tool schema and forwards it.
- Verification in progress: regression coverage is being run for 200/2,556 paging, individual-function coverage, token output/read matching, and Ghidra batch-page recovery. No claim of a successful 2,556-function semantic review is made until a corresponding live run demonstrates it.

### Recovery-loop and alternate-decompiler defects — 2026-11-26

- A saved `unresolved` function entry was treated as already read for paging, then the generic recovery path selected that same function for another `ghidra_read`. Recovery now loads the exact saved JSON row first, asks for one target-specific alternate decompiler only after that code is in context, and asks the model to synthesize/document a successful alternate result before trying another engine.
- Recovery read completion is bound to the Ghidra target hash so a same-named function from another binary cannot satisfy the current function. Alternate attempts/results are also scoped by source path and exact function.
- `/goal` wrapper text matched the autonomous-goal branch before the all-functions branch, reducing an all-functions goal from 4,096 rounds to 48. The round-budget precedence is corrected; regression covers the actual `/goal` wrapper.
- Rizin/radare2 targeted recovery previously fell back to `entry0`, which could return unrelated code as a function result. It now uses documented `pdg @ <target>` syntax, maps Ghidra-style `FUN_<address>` names to addresses, validates command-shaped function input, and reports non-pseudocode/error text as failure. Rizin documents `pdg @ <function>` and the function-at-address idiom in its official handbook: https://book.rizin.re/src/disassembling/intro.html.
- The generated IDAPython script failed during construction because nested f-string braces were evaluated by Infliction; its embedded newline literals also prevented indentation normalization. Script generation now uses a JSON-escaped target literal and preserves nested f-string syntax. A regression parses the generated script with a command-shaped target string.
- RetDec previously accepted a zero exit code without a generated pseudocode artifact and defaulted output beside the source DLL, so a stale `.c` file could appear to prove a fresh run. It now writes to a unique hash-bound workspace path by default and reports success only when a nonempty artifact was actually produced.
- Verification after these changes: full backend suite passed (1,299 tests, 1 skipped); this includes the new recovery, goal-budget, Rizin/radare2, IDA-script and RetDec-artifact regressions. No live multi-thousand-function semantic analysis has been demonstrated by these tests.

### Per-target function coverage — 2026-11-26

- A regression with two synthetic DLL manifests proved semantic coverage was keyed only by function name: reviewing `shared` in one file incorrectly closed the same-named function in a second file.
- Function inventories, code reads and semantic journals now keep binary target identity (SHA-256, with a stable path fallback) through completion accounting. Coverage counts are summed per target, and missing entries are reported with the target filename when multiple binaries are in scope.
- Verification: all 88 binary-analysis tests passed, including the new cross-target duplicate-name regression. Full backend suite passed (1,340 passed, 1 skipped, 285 subtests); Electron tests passed (161/161); packaged backend smoke passed. The fresh portable build and both Desktop copies match at SHA-256 `8D4885A05071E3677FECD10910758EF4704514AF9BD1F5AEDC4C40A2AF6DAC5C`.
- Remaining evidence gap: this validates workflow bookkeeping and packaging, not semantic correctness of a multi-thousand-function analysis or faithful source reconstruction. The live high-risk DLL was not used as a test target.

### Source-backed function review gates — 2026-11-26

- Research check: Ghidra's `DecompInterface` is designed for repeated decompilation of functions in one program; its headless analyzer supports project reuse. FLOSS emits versioned structured results including sample identity, runtime, string categories, and function-analysis counts; capa matches expert-authored rules over code-level features. Sources: [Ghidra DecompInterface API](https://ghidra.re/ghidra_docs/api/ghidra/app/decompiler/DecompInterface.html), [Ghidra Headless Analyzer README](https://github.com/NationalSecurityAgency/ghidra/blob/master/Ghidra/RuntimeScripts/support/analyzeHeadlessREADME.md), [FLOSS result schema](https://github.com/mandiant/flare-floss/blob/master/doc/results_document.md), [capa](https://mandiant.github.io/capa/).
- A new regression exposed another false-completion path: any one `read_json` pseudocode row set a single `function_text` boolean, while a model-written journal could count every remaining function as read and analyzed. Also, a journal alone could set `function_text=true` even when no pseudocode was read.
- Completion now keeps per-target code reads distinct from journal claims. One code excerpt cannot satisfy an all-functions request; `Status: analyzed` only counts after that function's code was actually read for the same binary; specific-function requests must match both the requested symbol and binary target. External symbols are no longer counted as code bodies.
- Verification: new tests first reproduced journal-only and wrong-function/wrong-binary false positives; the binary-analysis suite now passes (91 tests). Full-suite verification and repackaging are pending.

### REA pseudocode provenance and release verification — 2026-11-26

- A further targeted regression reproduced a false positive: pseudocode from a successful REA call on `other.dll` and `other_function` closed a request for `wanted.dll` and `wanted_function`.
- REA pseudocode now satisfies a targeted request only when its successful tool call belongs to the latest successfully opened requested binary and its `procedure`/`function`/`name` argument exactly matches the requested symbol. Generic unscoped decompilation requests retain the existing behavior.
- Verification: binary-analysis suite **94 passed**; complete backend suite **1,346 passed, 1 skipped, 285 subtests passed**; Electron suite **161 passed**. `npm run dist` completed, the packaged backend smoke test passed, and Desktop `infliction.exe` was replaced with the fresh portable build. Release and Desktop SHA-256 both equal `FFBD4A7D5BE4D70018F11A39E0A8E6D7A9A36E55BCB94F3DF98610C3F8E1851A`.
- This improves evidence attribution and prevents a wrong-target excerpt from being counted as progress. It does not prove that an LLM interpretation is semantically correct, nor demonstrate full-function comprehension or source reconstruction for arbitrary binaries; those require a live, independently scored analysis against benign fixtures with known behavior.
- Another regression found that journal status `thunk` was treated as if its code had been reviewed. Thunks are now required to have same-target code-read evidence and a semantic explanation; only `external` inventory entries can be handled without a body read. The regression failed before the change and passed after it.
- Post-change verification: binary-analysis suite **95 passed**; full backend suite **1,347 passed, 1 skipped, 285 subtests passed**; Electron suite **161 passed**; packaged backend smoke passed. A second fresh portable build was placed at `C:\Users\Gstv\Desktop\infliction.exe`; Desktop and release SHA-256 both equal `C133273AC90AA0C8C95973DB7C4D37CBF0BFA18CC1FE47AB39A4061B5DF3EAF9`.
- Current live-log diagnosis (run `40c06a2a047e4c498c702e883be0e8c4`, 2026-11-26): task was `Analysiere den binarycode von E:/Test4/Wldp.dll`. REA chose the ELF-only `inspect_binary_layout` and got `capability_unavailable`; ILSpy correctly failed because the file has no CLR directory; Ghidra/DIE were not executed in this run. The agent then wrote a self-authored root `decompile.json` claiming 278/278 Ghidra functions, without reading or invoking Ghidra output, and reflection marked the task complete. This is a concrete tool-routing, task-intent, and unsupported-completion defect.
- Fixes: explicit `binarycode` analysis now triggers exhaustive per-function workflow and requires an actual function inventory; PE/DLL/EXE tasks no longer receive REA's ELF-only `inspect_binary_layout`; a positive claim of complete Ghidra analysis now requires a successful Ghidra decompile result bound to the analyzed file hash and with `coverage_complete`, `covered_functions >= total_functions`, and matching stated count. A model-written manifest alone cannot prove the run.
- Regression tests reproduced the false completion, accepted a correct hash-bound Ghidra manifest, rejected a wrong-target hash, and verified binarycode task routing. Verification: binary analysis + MCP suites **146 passed**; full backend suite **1,352 passed, 1 skipped, 285 subtests passed**; Electron suite **161 passed**; packaged backend smoke passed. Fresh portable build copied to Desktop and verified at SHA-256 `E76D96B7644102B3C52EECE882E890AE97EBBD52C578AA8F38AB720AA10682BA`.
- The user requested pausing after the build and Desktop replacement. Live model semantics on a benign sample remain unverified; the local Ollama endpoint was not running, so no new live chat run was started.
