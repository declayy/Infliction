# General Coding Knowledge Implementation Plan

**Goal:** Add a local, source-linked programming knowledge base that is searchable by both Infliction and the knowledge UI.

**Architecture:** Keep curated content separate from retrieval logic. Expose one bounded search function through the existing tool catalog and HTTP API, then let the UI combine it with Windows/REA knowledge. Runtime retrieval stays offline and every entry carries direct authoritative sources.

**Tech Stack:** Python stdlib, existing FastAPI endpoints, Electron renderer, unittest.

## Scope

- Create `backend/coding_knowledge.py` with a stable entry schema, category index, bounded lexical ranking, and source links.
- Add `coding_knowledge_search` to the backend callable registry, schema, read-only parallel set, and agent prompt guidance.
- Add `/api/knowledge/coding-search` and merge its results into the existing knowledge panel search.
- Add focused regression tests for ranking, source attribution, bounds, and wiring.

## Review Focus

- Empty or whitespace-only queries return a useful prompt instead of an exception.
- Unknown topics clearly route to fresh research; they do not fabricate local coverage.
- Result limits are clamped, and each returned entry includes its sources and review date.
- Database content is paraphrased; source pages are linked, not copied.
- Coding retrieval does not replace the separate Windows/REA search or its policy.

## Tasks

1. Write failing unit tests for `coding_knowledge_summary()` and `search_coding_knowledge(query, limit=4)`.
2. Implement the curated knowledge module with language-agnostic fundamentals plus Python, JavaScript, .NET, Rust, security, testing, API, data, concurrency, packaging, performance, and file-format references.
3. Wire a read-only `coding_knowledge_search` tool and agent guidance for using it on non-trivial implementation/design questions.
4. Expose the same retrieval at `/api/knowledge/coding-search`; preserve the current Windows/REA endpoint.
5. Update the knowledge panel to query both collections and label the source category, then verify backend and renderer paths.

## Research Sources

- Python tutorial and unittest documentation
- MDN JavaScript language, modules, and Promise documentation
- Microsoft Learn dependency-injection guidelines
- The Rust Book
- OWASP Secure Coding Practices and Top 10
- PostgreSQL transaction and concurrency documentation
