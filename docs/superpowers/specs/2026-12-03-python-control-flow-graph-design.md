# Python Control Flow Graph Design

## Goal

Expose a bounded, static Python control-flow graph through the agent so it can inspect branches, loops, exits, and source evidence without executing project code.

## Prior-art comparison

CodeQL models control flow with [`ControlFlowNode` and `BasicBlock`](https://codeql.github.com/docs/codeql-language-guides/analyzing-control-flow-in-python/), connects graph evidence back to syntax locations, and uses the graph for reachability and data-flow queries. Python's [`ast` module](https://docs.python.org/3/library/ast.html) provides the syntax tree but does not provide a control-flow graph. This implementation therefore builds an explicit intraprocedural statement graph from ASTs and must report constructs whose exception/finalization semantics are not modeled; it must not claim CodeQL-level semantic completeness.

## Scope

- Add `control_flow_graph` as a read-only agent tool for bounded Python source trees and individual `.py` files.
- Build separate module/function scopes with stable node and edge IDs, source path/line evidence, and explicit synthetic entry, normal-exit, and exceptional-exit nodes.
- Model sequential statements, `if`, `for`/`async for`, `while`, loop `else`, `break`, `continue`, `return`, `raise`, and `assert`.
- Represent unsupported control constructs as opaque source nodes and report their kind/location; set coverage incomplete whenever parsing, traversal, or configured limits omit evidence.
- Paginate nodes, edges, callable/module scopes, and unsupported-construct evidence independently against one source snapshot; reject stale continuation requests.
- Keep `coverage_complete` honest across the entire filtered scope inventory: it is true only on the final scope page when every scope is representable and no page-level node/edge cap would truncate the graph. Report global unsupported/truncation totals separately from current-page totals.
- Cache compact scope inventories and parse only files needed for a continuation scope page after the first scan, so large repositories are not silently truncated by a global graph cap or reparsed fully for every cursor.
- Reuse the bounded Python scanner used by `call_graph`; never import, execute, or mutate analyzed source.
- Register schema, dispatcher, read-only policy, intent routing, model instructions, tests, and tracker evidence.
- Keep the masterplan item partial: this provider is Python-only and does not model Python exception/finally routing or other advanced semantics.

## Out of scope

- Multi-language CFGs, interprocedural edges, runtime traces, symbolic execution, dominance/post-dominance, SSA, or data-flow conclusions.
- Treating syntactic reachability as proof of runtime behavior.
- Claims that unsupported syntax has complete edge coverage.

## Acceptance

- Branches have distinct true/false successors; loops have body, exit, continue, break, and loop-else behavior represented explicitly.
- Returns and raises terminate normal flow and connect to their respective exits.
- Nested callables have separate scope graphs; defining a nested function does not merge its body into the parent flow.
- Unsupported constructs and parser/size/discovery failures remain visible and make coverage incomplete.
- Node/edge pages are deterministic for an unchanged snapshot and stale pages fail clearly.
- Scope and unsupported-evidence pages are deterministic, expose total counts/next offsets, and reuse the source snapshot while avoiding repeated whole-project AST parsing.
- Scope-page coverage remains incomplete on the final page when any earlier scope contains unsupported syntax; cursor offsets for nodes, edges, and unsupported details are reset when advancing to a new scope page.
- Production tool dispatch, read-only classification, and chat intent routing are covered by tests.
- Tests prove analyzed modules are never imported or executed.
