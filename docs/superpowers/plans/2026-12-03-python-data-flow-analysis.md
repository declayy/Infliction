# Python Data-Flow Analysis Implementation Plan

> **For agentic workers:** Follow the checked steps in order. The design is in `docs/superpowers/specs/2026-12-03-python-data-flow-analysis-design.md`.

**Goal:** Add a bounded, read-only local Python reaching-definitions/data-dependency graph with explicit uncertainty.

**Architecture:** Reuse Infliction's bounded Python scanner and intraprocedural CFG. Build a reaching-definitions fixed point per scope, then expose source-located def/use nodes and value-dependency edges through the existing tool registry with snapshot-bound pagination.

**Tech Stack:** Python 3.13, standard-library `ast`, existing CFG/scanner, pytest.

**Spec:** `docs/superpowers/specs/2026-12-03-python-data-flow-analysis-design.md`

## Global Constraints

- Never import or execute analyzed source.
- Use the same workspace path validation, file caps, filters, and source-snapshot behavior as the CFG tool.
- Treat definitions reaching a use as may-flow; do not claim infeasible branches are pruned.
- Distinguish exact name copies from transformed-RHS influence candidates.
- Unsupported syntax, dynamic bindings, graph caps, and failed scans make coverage incomplete.

## Review Focus

- Branches and loops merge definitions without dropping a path or retaining a killed assignment.
- `for` target definitions exist on iteration paths, not on an empty-loop exit.
- Nested functions/classes do not leak local definitions into the parent scope.
- Multiple reads/writes in one statement preserve source positions and read-before-write behavior.
- Stale snapshots, oversized graphs, deletes, unbound/external names, and unsupported AST constructs never appear complete.

---

### Task 1: Scope-level reaching-definitions core

**Files:** Create `backend/data_flow.py`; test `backend/tests/test_data_flow.py`.

- [x] Add failing tests for straight-line copies, reassignment kills, branch joins, loop fixed points/empty `for`, parameter entry definitions, nested-scope separation, and `del`.
- [x] Run the tests and confirm the missing `data_flow_analysis` tool is the expected failure.
- [x] Implement source-positioned definitions/uses and CFG-backed worklist reaching-definitions with edge-specific `for` target generation.
- [x] Emit `reaches_use`, `value_copy`, and `may_influence` edges; report unsupported binding/heap constructs and unresolved external-or-unbound uses.
- [x] Run the core tests and inspect a deterministic JSON example.

### Task 2: Bounded tool and agent integration

**Files:** Modify `backend/platform_schemas.py`, `backend/tools.py`, `backend/analysis_policy.py`, `backend/agent.py`; test registry/intent/policy integration in `backend/tests/test_data_flow.py`.

- [x] Expose scope, data-node, edge, unsupported, and unresolved-use pagination with stable snapshot validation and coverage totals; cap per-scope CFG work and total emitted results.
- [x] Reuse the bounded scanner/cache and parse only on the first request; reject a changed source snapshot on continuation.
- [x] Register the tool as read-only/parallel-readable and add English/German intent and paging instructions.
- [x] Test schema, dispatcher, policy, intent routing, independent pages, stale snapshots, caps, and no source execution.
- [x] Run the focused CFG/dataflow/project-intelligence integration suite.

### Task 3: Package and evidence

**Files:** Modify `backend/build_exe.py`, both masterplans, `docs/AI_Coding_Security_Masterplan_Execution.md`, this plan.

- [x] Include the module in frozen imports if required.
- [x] Run the full backend and frontend suites, then build and smoke-test the packaged backend.
- [x] Run a live dispatcher analysis on a small source fixture and a bounded project page; verify cursor/snapshot and global coverage fields.
- [x] Record exact evidence and keep the masterplan item partial for Python-only/intraprocedural limits.
- [x] Reconcile the checklist counts in both masterplans and the execution tracker.
