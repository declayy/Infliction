# Language Server Bridge Plan

**Goal:** Add a reusable LSP 3.x bridge for diagnostics, document symbols, definitions, implementations, type definitions, references, hover, and call hierarchy in the coding agent.

**Architecture:** A backend manager starts only known language-server executables found on PATH, keyed by workspace and language. A framed JSON-RPC stdio session handles initialization, requests, diagnostics notifications, document synchronization, bounded output, and shutdown. A read-only agent tool exposes the supported features; server absence is reported explicitly.

**Tech Stack:** Python subprocesses, JSON-RPC/LSP stdio framing, FastAPI tool registry.

**Spec:** `C:\Users\Gstv\Downloads\AI_Coding_Security_Masterplan_Erweitert.md`, section 7, `LSP`.

## Constraints
- Never invoke a shell; launch a fixed allow-list of language-server binaries.
- Source paths remain inside the workspace; open-document payloads and protocol messages are bounded.
- Missing servers and unsupported languages return actionable structured errors.
- All owned language-server processes stop during backend shutdown.

## Tests
- [x] Protocol framing handles fragmented bodies, Unicode byte counts, malformed/oversized frames, invalid JSON-RPC IDs, notifications, and server errors.
- [x] Synthetic stdio server proves initialize, open, request, diagnostics, and shutdown.
- [x] Tool tests cover path escape, unsupported/missing server, invalid positions, pending diagnostics, registry wiring, agent selection, status dispatch, implementations, type definitions, and incoming/outgoing call hierarchy.
- [x] Focused suite: 13 tests and 3 subtests pass. Full backend suite: 2,381 passed, 1 skipped, 707 subtests, exit 0.
- [x] Live verification through the production tool dispatcher with `python-lsp-server` 1.15.0 in an isolated temporary venv: status, symbols, diagnostics, definition, references, and hover all returned valid results and the server shut down cleanly.
- [ ] Desktop-PATH and real UI chat round-trip; Python is verified, TypeScript/Go/Rust and implementation/type-definition/call-hierarchy against live providers remain unverified.
