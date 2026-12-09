# Cross-language Analysis Plan

## Goal

Add a read-only, evidence-labelled workspace analysis that follows statically identifiable calls across protocol or runtime boundaries. It must connect literal HTTP clients to static routes, pair Electron IPC channels, and inventory FFI/native-library and gRPC boundary candidates without presenting candidate matches as runtime proof.

## Design evidence

- Electron documents channel-based IPC between `ipcMain` and `ipcRenderer`, including request/reply `invoke` and `handle`; `contextBridge` should expose narrow wrappers rather than the entire IPC object: https://www.electronjs.org/docs/latest/tutorial/ipc and https://www.electronjs.org/docs/latest/api/context-bridge/.
- CodeQL's JavaScript/TypeScript guidance models data flow as explicit source/sink/path relations; this first iteration is intentionally a bounded static boundary index, not a substitute for interprocedural data-flow analysis: https://codeql.github.com/docs/codeql-language-guides/analyzing-data-flow-in-javascript-and-typescript/.

## Implementation steps

1. Add failing tests for Python-route ↔ JS/TS HTTP pairing, Electron request/reply channel pairing, unresolved dynamic URLs, FFI candidates, independent pagination, and stale snapshots.
2. Implement bounded source scanning with comment/string-aware JS call extraction, Python AST call extraction, route matching, explicit evidence fields, and scan/coverage diagnostics. Dependency/build/runtime trees are excluded and reported; unsupported language source files are counted instead of being silently represented as covered.
3. Register the tool as a read-only project-analysis capability; add schema, dispatcher, parallel-read registry, and intent guidance.
4. Run focused and full backend/frontend suites; exercise the tool on the real workspace and inspect coverage/false-positive behavior.
5. Update both masterplans and the execution tracker. Keep the checklist item partial while broad language/runtime semantics and deeper FFI symbol resolution remain unavailable.

## Acceptance criteria

- HTTP links require a literal route candidate and an observed static route declaration; ambiguous and unmatched results remain distinct.
- Electron IPC links require the same literal channel at a renderer sender and a main-process handler. Main-to-renderer sends are paired with renderer listeners.
- Dynamic targets and FFI/gRPC candidates are visible but are not claimed as resolved links.
- Results paginate deterministically under a content snapshot and reject stale continuations.
- Scan caps, parse errors, limitations, and incomplete coverage are explicit.
- No project source is executed.

## Completion evidence

- 7 focused tests passed, including HTTP/route and template-wrapper pairing, Electron IPC, dynamic targets, FFI/gRPC candidates, ignore trees, paging, stale snapshots, and default HTTP methods.
- Full backend: 2,445 passed, 1 skipped, 755 subtests. Frontend: 186 passed.
- Live workspace scan: 3.9 s; 283 scanned files, 7.2 MB, 138 boundary records; 13 HTTP and 3 IPC matches; scan completed while semantic `coverage_complete` remained false.
- `npm run dist` and the packaged backend smoke test passed; desktop executable hash matched the new release.
