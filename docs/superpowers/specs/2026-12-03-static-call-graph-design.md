# Static Call Graph Design

## Goal

Add a bounded, paginated Python call-graph tool that returns stable function identities, source locations, static-use edges, unresolved targets, and explicit coverage state.

## Existing implementation comparison

- PyCG's current Rust rewrite provides call-site records, unknown-call causes, and value-flow analysis, but its official repository currently says the Rust engine has no release and must be installed from source with Cargo. Do not silently substitute the older PyPI Python engine for it.
- Pyan3 2.9.0 is a published Python 3.10–3.15 package, runs on Python 3.13, analyzes source statically without importing or executing it, and exposes an in-memory `CallGraphVisitor.from_sources` API. It tracks assignments, imports, lexical scope, inheritance, and higher-order uses, but describes its analysis as approximate and does not model runtime-built code.
- CodeQL builds a relational database with AST, control-flow, and data-flow representations and supports deeper semantic queries, but it is a separate CLI/database workflow and is not installed with Infliction.

Use Pyan3 as the bundled Python-only static provider. Preserve its `uses` semantics in output; identify direct call-expression candidates separately using source AST locations and never label every use edge as a proven call. Keep LSP call hierarchy as the live semantic option for supported languages when a server is installed.

## Scope

- Add `call_graph(path, node_offset, edge_offset, node_limit, edge_limit, snapshot, file_limit)` as a read-only registered tool.
- Analyze `.py` files from bounded in-memory source strings. Never import or execute project code. Exclude generated/build/work/vendor and test/QA directories by default, report every excluded directory, and expose explicit switches to include those trees.
- Return defined callable nodes with module-qualified names, workspace-relative source paths, and definition lines.
- Return Pyan `uses` relationships between callables plus lexical-only unresolved call candidates, with evidence, relation kind, and approximation notes.
- Add candidate call-site rows only when a source `ast.Call` in the caller's own lexical body matches the target name; do not treat a name match as semantic proof.
- Page sorted nodes and edges with one shared snapshot; validate snapshots against current source contents on every continuation request.
- State file/byte limits, syntax/read skips, unresolved targets, separate node/edge totals, provider version, and unsupported language scope in the result.
- Add bounded in-memory caching for normalized graph pages.
- Package Pyan3 and its runtime dependency with the backend and include its license/notice.
- Route explicit call-graph requests to the new tool. Keep the masterplan item partial until non-Python static providers and real UI navigation are verified.

## Out of scope

- Runtime tracing, cross-language graph merging, complete indirect-call resolution, control-flow/data-flow graphs, or a call-graph viewer.
- Claims that the graph covers code created with `eval`, reflection, generated modules, or dynamic dispatch beyond the provider's static model.

## Acceptance

- A two-module package produces expected caller/callee edges, stable qualified nodes, and correct workspace source locations, including imported aliases that share a function name.
- Direct call candidates have their exact source line; imported aliases, higher-order calls, and non-call references retain approximate-use labeling without invented call-site evidence.
- Unknown call targets, excluded directories, and incomplete scanning remain visible in the JSON result.
- Pagination returns every node/edge exactly once for an unchanged snapshot and rejects stale snapshots.
- A real Python 3.13 sample is analyzed through the production tool dispatcher; an audit confirms the sample module was never imported or executed.
- Unit, integration, and backend tests pass; the packaged executable passes smoke test.
