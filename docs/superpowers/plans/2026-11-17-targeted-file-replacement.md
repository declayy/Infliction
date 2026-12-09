# Targeted File Replacement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox syntax for tracking.

**Goal:** Add a workspace-sandboxed exact text replacement tool so small code repairs do not require full-file rewrites.

**Architecture:** Implement the operation in `Workspace`, expose it in the existing tool schema/dispatcher, and register it in Agent mutation and test tracking. Exact occurrence counts and workspace path resolution prevent ambiguous or external edits.

**Tech Stack:** Python, pathlib, unittest.

**Spec:** `docs/superpowers/specs/targeted-file-replacement.md`

## Global Constraints

- Keep all reads and writes inside the active workspace.
- Reject missing, ambiguous, empty, and no-op replacements.
- Preserve existing `write_file` and `append_file` behavior.
- Re-run Python tests after any Python replacement.

## Review Focus

- Missing old text leaves the file byte-for-byte unchanged.
- Multiple matches are rejected unless the requested count matches exactly.
- Outside-workspace paths are rejected.
- Python replacement invalidates the previous successful unittest run.
- Replacing test source counts as a successful test-file edit.

---

### Task 1: Workspace operation

**Files:** `backend/tools.py`, `backend/tests/test_tool_test_runner.py`

**Interface:** `Workspace.replace_in_file(path: str, old_text: str, new_text: str, expected_count: int = 1) -> str`

- [ ] Add tests for exact replacement, missing text, ambiguous count, no-op, and path escape.
- [ ] Run those tests and confirm they fail because the operation is absent.
- [ ] Implement the minimal workspace method.
- [ ] Run the focused tests.

### Task 2: Tool and Agent integration

**Files:** `backend/tools.py`, `backend/agent.py`, `backend/tests/test_agent_reflection.py`

- [ ] Expose the tool and prefer it for small edits in existing files.
- [ ] Include it in Python mutation accounting, test verification invalidation, and test-file detection.
- [ ] Add schema and tracking regression tests; watch them fail before implementation.
- [ ] Run the full backend suite and compile checks.
