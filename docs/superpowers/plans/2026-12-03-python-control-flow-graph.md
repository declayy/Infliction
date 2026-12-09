# Python Control Flow Graph Implementation Plan

> **For agentic workers:** Follow the checked steps in order. The design is in `docs/superpowers/specs/2026-12-03-python-control-flow-graph-design.md`.

**Goal:** Add a bounded Python CFG tool with explicit evidence and honest coverage.

**Architecture:** Implement the AST graph builder in a focused `control_flow.py` module and reuse `project_intelligence._call_graph_scan` for bounded static source discovery. Wire it through the existing platform schemas, tool dispatcher, read-only catalog, and agent intent selection.

**Tech Stack:** Python 3.13, standard-library `ast`, existing tool registry and pytest suite.

**Spec:** `docs/superpowers/specs/2026-12-03-python-control-flow-graph-design.md`

## Global Constraints

- Never import or execute project source.
- Preserve workspace path validation and existing scanner size/file exclusions.
- Mark unsupported or omitted control flow as incomplete; never infer execution certainty from a static edge.
- Bind pagination to a fresh source snapshot.

## Review Focus

- `break` bypasses loop `else` while natural exhaustion enters it.
- `continue` reaches the correct loop header even in nested loops.
- Nested functions remain separate control-flow scopes.
- Unsupported constructs do not silently appear complete.
- Mutating source between pages invalidates the cursor.

---

### Task 1: CFG graph builder

**Files:** Create `backend/control_flow.py`; test `backend/tests/test_control_flow.py`.

**Interface:** `control_flow_graph(ws, *, path='.', file_limit=1500, node_offset=0, edge_offset=0, node_limit=200, edge_limit=400, snapshot=None, function=None, include_tests=False, include_generated=False) -> str`.

- [x] Write tests for if branches, loop back-edges, break/continue, loop else, return/raise exits, and nested-scope separation.
- [x] Run those tests and confirm they fail because the module/tool does not exist.
- [x] Implement a deterministic statement CFG with synthetic scope entry/exit nodes, stable IDs, source locations, and explicit unsupported-construct records.
- [x] Add bounds, stale-snapshot rejection, independent node/edge/scope/unsupported-evidence pagination, and scan-completeness reporting by reusing the call-graph scanner.
- [x] Cache bounded scope metadata and parse only files needed for a continuation scope page; keep incomplete coverage explicit for scan and graph limits.
- [x] Run the focused CFG suite and confirm it passes.

### Task 2: Tool and agent integration

**Files:** Modify `backend/platform_schemas.py`, `backend/tools.py`, `backend/analysis_policy.py`, `backend/agent.py`; test `backend/tests/test_control_flow.py` and `backend/tests/test_project_analysis_tools.py`.

- [x] Add the schema and platform mapping, import the handler in platform dispatch, and add the tool to read-only and parallel-read catalogs.
- [x] Add English/German CFG intent markers and instruct the agent to page both collections to completion with the same snapshot and report coverage gaps.
- [x] Test registry dispatch, schema shape, policy classification, and intent selection.
- [x] Test scope/unsupported cursor completion and large-repository coverage without silent scope truncation.
- [x] Run focused integration tests.

### Task 3: Package and tracker evidence

**Files:** Modify `backend/build_exe.py`, `docs/AI_Coding_Security_Masterplan_Execution.md`, both masterplans, this plan.

- [x] Add the new module to frozen imports if the existing build configuration does not already collect it.
- [x] Run CFG and related project-intelligence suites, then the backend suite if runtime permits.
- [x] Run the packaged backend smoke test and a live dispatcher scan on the project source.
- [x] Record exact evidence and keep CFG partial with Python/exception-model limitations.
- [x] Update both masterplans and execution tracker without claiming the overall plan complete.

