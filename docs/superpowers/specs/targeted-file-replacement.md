# Targeted File Replacement

## Goal

Let Infliction make small, exact edits without regenerating a whole file, reducing token use and limiting unrelated changes.

## Constraints

- All paths remain confined to the active workspace.
- Replacement is exact and fails when the old text is absent or has an unexpected occurrence count.
- Empty old text and no-op replacements are rejected.
- Existing full-file and append operations remain available.
- Python changes made through replacement invalidate prior test verification and must be tested again.

## Acceptance

- One exact replacement updates only the intended text.
- Missing text, duplicate matches, no-op input, and outside-workspace paths are rejected without modifying files.
- The tool is exposed for coding tasks and participates in mutation and unittest tracking.
