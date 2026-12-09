# Knowledge Graph Implementation Plan

**Goal:** Implement workspace-scoped entities and typed relationships with verifiable source provenance for both memory and project intelligence requirements.

**Architecture:** Store a versioned graph in `.infliction/knowledge-graph.json`, using atomic replacement and process-local locking. A dedicated `knowledge_graph_tool` exposes sourced entity/relation writes and bounded list/search/read operations, with write actions classified by the existing mutation policy.

**Tech Stack:** Python, JSON, existing tool schemas/dispatch, pytest.

**Spec:** `C:/Users/Gstv/Downloads/AI_Coding_Security_Masterplan_Erweitert.md`, Knowledge Graph requirements in memory and project intelligence sections.

## Review Focus
- Missing or invalid provenance: writes must fail without changing graph state.
- Dangling relationships: relation endpoints must already exist.
- Workspace isolation: no graph data may leak between roots.
- Corrupt JSON / interrupted writes: readers must fail safely and writes replace atomically.
- Tool discoverability and mutation policy: all read actions remain read-only; graph writes are tracked as mutations.

## Tasks
1. Add failing tests for entity/relation persistence, source provenance, search, validation, isolation, and tool registration/policy.
2. Implement the graph persistence module with bounded inputs, IDs, provenance, and atomic writes.
3. Add the agent tool, schema, dispatch, registry grouping, routing, mutation policy, and executable hidden import.
4. Run targeted tests and the complete backend suite; update both tracker rows only with evidence.
