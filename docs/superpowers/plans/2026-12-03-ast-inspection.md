# AST Inspection Implementation Plan

**Goal:** Complete the masterplan AST item with bounded, paginated Tree-sitter syntax-node inspection and explicit parse-error evidence.

**Architecture:** Add a read-only `inspect_ast` tool beside `code_index` and `find_symbol`. It parses one workspace file, returns preorder nodes with byte/line/column ranges and parent indexes, and binds continuation pages to the source SHA-256. It reuses the existing language map, parser cache, workspace path checks, tool registry, and read-only capability model.

**Tech Stack:** Python, Tree-sitter language pack, existing ToolRegistry and pytest suite.

**Spec:** `C:\Users\Gstv\Downloads\AI_Coding_Security_Masterplan_Erweitert.md`, section 7, `AST`.

## Global Constraints
- Never execute source files.
- Workspace paths only; unsupported languages and oversized files report explicit errors.
- Bound parse size, node count, page size, and response bytes; never return a misleading complete total on truncation.
- Continuation pages require the same source hash.

## Review Focus
- Malformed source must preserve syntax-error node ranges instead of failing silently.
- Unicode source must report byte offsets and human-readable line/column positions consistently.
- Oversized/node-heavy files must report incomplete coverage with no false total.
- Stale continuation cursors must fail after source changes.

### Task 1: Read-only AST tool
**Files:** `backend/symbol_retrieval.py`, `backend/tools.py`, `backend/tests/test_symbol_retrieval.py`, `backend/tests/test_tool_registry.py`.
- [x] Add failing parser/pagination/coverage/schema tests.
- [x] Implement bounded preorder AST extraction and hash-bound pagination.
- [x] Register the tool as read-only and verify focused tests.
- [x] Update both checklists and execution tracker only after verification.
