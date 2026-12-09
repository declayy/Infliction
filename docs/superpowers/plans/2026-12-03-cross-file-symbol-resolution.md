# Cross-file Symbol Resolution Plan

## Goal

Extend the existing static architecture map with verifiable local symbol-import relationships. Keep module-import edges and symbol-binding edges distinct, paginate each independently, and reject continuation after a content snapshot changes. Never claim runtime use, type binding, or certainty where the source does not prove it.

## Current state

`architecture_mapping` scans Python and JS/TS modules and reports local import edges. Python imports are parsed with `ast`; JS/TS specifiers use a regular expression. `aider_repo_map` adds unique-name heuristic references but does not resolve imported aliases. The masterplan item is therefore still partial.

## Approach

Use the already parsed Python AST to collect module-level definitions and `from ... import ...` bindings. Resolve a binding only when the imported module and one top-level definition are unique in the scanned workspace. Emit source/target paths, imported/bound names, import and definition lines, and an explicit candidate-resolution basis. Distinguish unresolved local names from imports whose target is outside the scanned workspace. Add independent import-edge and symbol-edge cursors under a snapshot that hashes the scanned content; expose separate symbol coverage so `scan_complete` cannot imply symbol-analysis completeness. Keep JS/TS symbol resolution explicitly unsupported in this increment.

## Tests and implementation

1. [x] Add failing tests for aliased local symbol imports, ambiguous duplicate definitions, and imports outside the workspace.
2. [x] Implement the bounded Python symbol-resolution pass in `architecture_mapping`.
3. [x] Add mixed-language coverage, independent cursor, stable snapshot, and changed-snapshot tests.
4. [x] Update schema, agent instructions, both masterplans, and the execution tracker.
5. [x] Run focused tests and the backend suite; build, smoke-test, and replace the desktop release.

## Verification

- `test_project_intelligence.py` architecture-mapping cases: **12 passed**.
- Focused project-intelligence, agent-tool, tool-registry, and analysis-policy suite: **183 passed, 41 subtests**; platform-intent route checks: **2 passed, 282 subtests**.
- Full backend: **2,437 passed, 1 skipped, 746 subtests**. Frontend: **186/186 passed**.
- Live scan of the selected `backend` subtree: **430 files**, **540 module-import edges**, **1,240 Python symbol-import candidates**, 6.271 s. `scan_complete=true`; symbol coverage correctly remains incomplete because JS/TS symbol resolution is unsupported. Two unresolved local names remain visible with source lines; no local target was skipped after the larger bounded read caps.
- `npm run dist` and packaged backend smoke test passed. Desktop `infliction.exe` was replaced and verified against `frontend/release/infliction.exe`: SHA-256 `C77970E92E5AA94ACD2332F5AD896D152E9568546E6DB0BBB38B3AAE40DD03A0`, size 367,078,608 bytes.

## Limits

No source execution, dynamic `__getattr__`, import hooks, star imports, conditional/re-export semantics, overload/type binding, or JS/TS symbol resolution. Keep these visible in the result and plan status.
