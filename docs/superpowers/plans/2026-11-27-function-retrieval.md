# Function Retrieval Implementation Plan

> **For agentic workers:** Implement inline with test-driven development; follow the steps in order.

**Goal:** Let the agent retrieve source function definitions by name with signature, location, bounded body excerpts, and explicit pagination across common languages.

**Design:** Add a read-only `find_symbol` workspace tool backed by the already-installed Tree-sitter language pack. It scans supported source suffixes deterministically, reports parse/search truncation, and never claims completeness when file caps are reached. The agent offers it for workspace tasks; existing read tools remain available for full-range follow-up.

**Files:** `backend/symbol_retrieval.py` performs bounded syntax search; `backend/tools.py` registers its schema and dispatcher; `backend/analysis_policy.py` treats it as read-only; `backend/agent.py` selects it for workspace tasks; tests cover Python, C-family/C#, pagination, truncation, and tool availability.

### Steps

- [x] Add failing unit tests for exact and qualified symbol retrieval, multiple languages, pagination, unsupported parsers, and truncated source.
- [x] Implement deterministic, bounded Tree-sitter traversal with exact location/signature/body evidence and incomplete-scan reporting.
- [x] Register the read-only tool in schema, dispatcher, analysis policy, and agent tool selection.
- [x] Verify targeted tests, then full backend suite; update the masterplan tracker with evidence and remaining gaps.

### Review Focus

- Source files beyond size/file limits must produce an explicit incomplete status.
- Function-like nodes without a direct `name` field (notably C/C++) must resolve their declarator without inventing identifiers.
- Each returned body must remain inside output bounds; pagination must not silently drop matching definitions.
