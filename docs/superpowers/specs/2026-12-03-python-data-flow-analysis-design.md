# Python Data-Flow Analysis Design

## Intent

Add a read-only agent tool that explains which local Python definitions may reach a use and how local variable values are passed through assignments. This fills the masterplan's Data Flow Analysis item with inspectable source evidence, rather than an unexplained claim that two values are connected.

## Prior-art comparison

- CodeQL separates local intraprocedural flow from slower, less precise global flow. Its shared library is built on a language-specific flow graph and explicit flow-step relations; taint is a separate extension for non-value-preserving influence.
- Semgrep's open-source taint mode is lightweight and intraprocedural, driven by rule-defined sources, sinks, sanitizers, and propagators. That fits security rules, but not a general inventory of local definitions and uses.
- Joern builds data-flow traversals over a Code Property Graph and exposes source/sink reachability and path output. Its CPG and language frontends are substantially broader than Infliction's current AST/CFG infrastructure.
- The local machine has no `codeql`, `semgrep`, or `joern` CLI on PATH. The selected approach is a native Python local reaching-definitions/data-dependency graph that reuses the bounded scanner and CFG already in Infliction. It is intentionally partial rather than pretending to match those engines.

## Goals

- Model local Python name definitions and loads within each module/function/class-body scope.
- Use CFG predecessors and a finite fixed-point analysis so assignments in branches and loops are reported as possible reaching definitions.
- Track parameters, simple assignments, annotated/augmented assignments, imports, function/class bindings, deletes, and `for`/`async for` target assignments.
- Link reaching definitions to uses, and link definitions used by an assignment to the new definition. Label exact name copies separately from transformed-value influence candidates.
- Return stable source-located nodes and edges with independent node/edge/unsupported/unresolved pagination tied to the same source snapshot.
- State unsupported syntax and semantic limits explicitly; never import or execute the workspace.

## Non-goals

- Cross-function, cross-file, cross-language, heap/alias, pointer, reflection, or runtime data flow.
- Built-in taint policy, source/sink vulnerability claims, sanitizer judgments, or claims that an input influences a call's result unless an explicit local assignment expression supports that candidate.
- Replacing CodeQL, Semgrep, Joern, or a compiler's semantic model.

## Model and evidence

Each scope produces definition and use nodes identified by workspace-relative path, qualified scope, variable name, line, column, and kind. `reaches_use` edges mean a definition may reach a load through the modeled CFG. `value_copy` edges are emitted only for a simple name-to-name assignment. Other assignment RHS dependencies use `may_influence`; they are not proofs that an operator or called function returns a value derived from each argument. Branch joins are may-analysis unions. Every node and edge carries source coordinates, and each response states snapshot, scan limits, unsupported constructs, and coverage.

The fixed-point transfer kills previous local definitions on assignment, generates the new definition, and applies loop-target definitions only on the loop-iterate edge. Must-definition state uses reachable CFG nodes and a greatest fixed point so loop back-edges do not incorrectly make pre-loop definitions maybe-unbound. Parameters are definitions at scope entry. `del` kills reaching definitions without producing a value. Module globals, closure/nonlocal bindings, attributes/subscripts, walrus expressions, lambdas, comprehensions, dynamic-scope access/mutation, and exception/with/match control flow are reported as unsupported when they affect the analyzed scope. Reaching definitions and unresolved uses carry use IDs and source locations.

## Limits

Python only; local scopes only; finite source, scope, CFG, node, edge, and worklist caps. Dynamic execution, reflection, aliasing, external-library behavior, infeasible branch pruning, exception/finally routing, and interprocedural return/argument matching remain unknown. `coverage_complete` is true only after all pages for the selected scope set are exhausted and no unsupported or truncated evidence remains.
