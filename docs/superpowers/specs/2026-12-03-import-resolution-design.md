# Import Resolution Design

## Intent

Make the existing `architecture_mapping` import graph more trustworthy so project analysis does not report missing edges as complete or resolve a relative Python import to the wrong module.

## Goals

- Resolve Python package-relative imports, including `from . import sibling`, against files inside the selected workspace.
- Mark parse/read/size omissions as incomplete coverage.
- Preserve the existing read-only tool and response fields while exposing enough status to distinguish incomplete scans from complete scans.
- Keep unresolved, external, dynamic, and ambiguous imports explicitly uncertain.

## Non-goals

- Execute project code or import modules.
- Claim runtime dependency or call relationships.
- Implement every language or build-system alias in this pass; unsupported resolution remains visible and the masterplan item stays partial.

## Approaches

- Keep the current heuristic unchanged: smallest change, but retains a known relative-import error and misleading completeness.
- Replace the tool with an LSP-only resolver: better semantic navigation when servers exist, but unavailable/offline projects would lose useful static coverage.
- Improve the existing static workspace mapper (chosen): fix Python relative-import semantics and coverage reporting without new dependencies; keep evidence local and mark unresolved scope honestly.

## Constraints

- Selected workspace is the only resolution boundary.
- No imports are executed.
- Existing `architecture_mapping` callers and its established result fields remain compatible.
- The feature remains partial until other language/build conventions receive precise resolvers and real-project tests.
