# Import Resolution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Correct the static workspace import graph's Python relative-import resolution and make incomplete scans explicit.

**Architecture:** Extend the existing `architecture_mapping` tool; do not add another resolver or execute imports. Keep current graph and response compatibility, and add explicit evidence and coverage state where tests demonstrate a bug.

**Tech Stack:** Python `ast`, existing workspace traversal, pytest.

**Spec:** `docs/superpowers/specs/2026-12-03-import-resolution-design.md`

## Global Constraints

- Resolve only against scanned files inside the selected workspace.
- Never execute or import project modules.
- Preserve existing result keys and read-only tool registration.
- Report partial scan coverage when a file cannot be parsed or read.

## Review Focus

- Relative `from . import sibling` must not resolve one package level too high.
- Invalid Python syntax must make import-analysis coverage incomplete.
- Per-file size skips must make import-analysis coverage incomplete.
- An edge output cap must remain distinguishable from file/parse coverage.
- Workspace path containment and the existing response schema must remain unchanged.

### Task 1: Fix Python package-relative import mapping and coverage state

**Files:**
- Modify: `backend/project_intelligence.py`
- Test: `backend/tests/test_project_intelligence.py`

**Interfaces:**
- Consumes: `architecture_mapping(ws, path, file_limit, edge_limit)`.
- Produces: existing graph response with accurate `scan_complete`, `parse_or_read_errors`, and relative import targets.

- [x] Add a regression where `pkg/consumer.py` uses `from . import sibling` while a separate workspace-root `sibling.py` exists; only `pkg/sibling.py` may be linked.
- [x] Add regressions proving syntax errors and a source file above the per-file byte cap set `scan_complete=false`, while `edges_truncated` remains independent.
- [x] Run the new tests and confirm they fail against current behavior: 3 failed as expected.
- [x] Fix the empty-module relative-import construction and set scan completeness false for parse/read/size omissions without changing legacy output keys.
- [x] Run the focused architecture-mapping tests and the backend suite: 65 passed; full backend 2,384 passed, 1 skipped, 707 subtests.
- [x] Update both masterplans and the execution tracker as partial; preserve the distinction between local import edges and runtime dependencies.
- [x] Build the executable from the updated source, smoke-test the backend, and replace the Desktop copy only after hash verification: both EXEs match SHA-256 `23DE75CE0C011F2EA86AAC0413613E7B4C9EFE96C6D0670A0A1DB6FA430586E4`.
