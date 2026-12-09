# Workspace Symbol Index Implementation Plan

> **For agentic workers:** Execute in this order and verify every checkbox.

**Goal:** Provide a bounded, syntax-aware, paginated inventory of source definitions with honest coverage and stale-snapshot detection.

**Architecture:** Reuse the existing Tree-sitter parser cache and language/scope helpers from `symbol_retrieval.py`. Expose a read-only `code_index` tool through the existing registry, make it available for project and symbol tasks, and report skipped files/parser failures rather than claiming completeness.

**Tech Stack:** Python, Tree-sitter language pack, existing Workspace and ToolRegistry.

**Spec:** `C:\Users\Gstv\Downloads\AI_Coding_Security_Masterplan_Erweitert.md`, sections 7 (AST, Symbol Index, Definitions, Cross-file Analysis) and 8 (Repository Mapping).

## Global Constraints

- Stay within the selected workspace and existing file/byte limits.
- Sort paths and symbols deterministically so cursors are stable.
- Report scan incompleteness and never label partial coverage complete.
- Require a matching snapshot for continuation pages.
- Bound both page size and serialized output.

## Review Focus

- Modified source between pages must invalidate the cursor.
- Large/unreadable/unsupported files must be visible in coverage.
- Duplicate qualified symbols across files must remain separate entries.
- Output limits must still advance the cursor or return a clear error.
- Tool selection must expose the index for project-wide and symbol-inventory tasks.

### Task 1: Contract regressions

**Files:**
- Modify: `backend/tests/test_symbol_retrieval.py`

- [x] Add RED tests for symbol listing, paging, stale snapshot, deterministic order, partial coverage, and tool discoverability.
- [x] Run those tests and verify they fail because `code_index` is unavailable.

### Task 2: Syntax-aware index

**Files:**
- Modify: `backend/symbol_retrieval.py`

- [x] Implement `code_index(workspace, path=".", offset=0, limit=100, snapshot="")`.
- [x] Reuse Tree-sitter and report classes, functions, methods, parser errors, large files, unreadable files, file/byte truncation, stable snapshot, and page metadata.
- [x] Verify the new direct tests pass.

### Task 3: Tool wiring

**Files:**
- Modify: `backend/tools.py`
- Modify: `backend/platform_schemas.py`
- Modify: `backend/analysis_policy.py`
- Modify: `backend/agent.py`
- Modify: `backend/tests/test_symbol_retrieval.py`

- [x] Register `code_index` as read-only and paginated.
- [x] Offer it for project analysis and symbol/function inventory tasks.
- [x] Verify direct dispatch, read-only classification, parallel eligibility, and model tool selection.

### Task 4: Verification and tracker

- [x] Run focused symbol, tool registry, policy, and agent-selection suites.
- [x] Update the masterplan tracker with only verified coverage and remaining limits.
