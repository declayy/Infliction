# Static Call Graph Implementation Plan

## Design

See `docs/superpowers/specs/2026-12-03-static-call-graph-design.md`.

## Steps

1. Add failing dispatcher, routing, output, evidence, coverage, snapshot, and pagination regressions.
2. Implement bounded source discovery, Python module naming, static Pyan adapter, exact call-candidate evidence, and snapshot-paged graph cache.
3. Register schema, callable, read-only policy, parallel-read/catalog category, and agent routing/instructions.
4. Pin/package Pyan3 2.9.0 and Jinja2 runtime; add third-party notice/license.
5. Run focused tests, a live multi-module project analysis, backend suite, smoke test, desktop build, and desktop hash verification.
6. Update both masterplans and execution tracker only with verified coverage; leave cross-language static graph and viewer work open.

## Progress

- [x] Failing regressions
- [x] Implementation and wiring
- [x] Runtime/build/license packaging
- [x] Verification and checklist update

## Verification

- Backend: 2,397 passed, 1 skipped, 715 subtests.
- Live dispatcher: 82 Python files, 2,004 defined nodes, 4,410 edges, complete coverage within the reported default scope; first analysis 27.02 seconds.
- Packaged backend smoke test passed, including Pyan3 2.9.0 runtime/metadata validation.
- Desktop release SHA-256: `245B71A3077460AB67BD92242C2B599566FF043C77F3D8CD6CE10B774EBA39C4`.

The masterplan item remains partial because cross-language providers, runtime dispatch certainty, and UI navigation are not implemented.
