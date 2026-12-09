# Infliction UI 2.0 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver the approved gothic Infliction UI 2.0 across navigation, component styling, contextual actions, motion, responsiveness, and packaged-build verification.

**Architecture:** Keep Electron, vanilla JavaScript, Monaco, and existing panel IDs. Add grouped activity navigation and a shared context-menu primitive, then organize the existing design tokens and responsive shell in place. Preserve all panels and renderer contracts; verify each stage in the existing Node renderer suite and Electron.

**Tech Stack:** Electron, vanilla JavaScript, CSS custom properties, Monaco, Node test runner, happy-dom.

**Spec:** `docs/superpowers/specs/2026-11-23-infliction-ui-v2-design.md`

## Global Constraints

- Every current panel and top-level action remains reachable and keeps its current behavior.
- Navigation groups are Workspace, Agent, Review, and Tools; Settings remains pinned.
- Menus are keyboard accessible, target-bound, bounded to the window, and close predictably.
- Custom colors, local background image, area opacity, borders, and common corner treatment persist.
- Motion respects reduced-motion preference and pauses when hidden.
- Keep the existing Electron/vanilla renderer and add no UI framework.

## Review Focus

- A panel reached through an agent action while hidden by its group must select its group and become visible.
- Switching groups must preserve the current panel and focus behavior where possible.
- Overflow widths must not hide Settings or make a panel unreachable.
- The appearance editor's custom background/opacity must remain legible after layout changes.
- Reduced-motion and hidden-window states must stop ongoing effects.

---

### Task 1: Grouped activity navigation

**Files:**
- Modify: `frontend/renderer/index.html`
- Modify: `frontend/renderer/app.js`
- Modify: `frontend/renderer/styles.css`
- Test: `frontend/tests/renderer.test.mjs`

- [ ] Add failing tests for group membership, pinned settings, group persistence, programmatic panel reveal, and all panels reachable.
- [ ] Implement the four named groups with labeled panel buttons, a visible overflow treatment where needed, persistent group selection, and pinned Settings.
- [ ] Ensure `ui_action`, Self-Review, and other programmatic panel navigation selects the owning group before activating a panel.
- [ ] Run the focused tests and full renderer suite.

### Task 2: Brand and visual system

**Files:**
- Modify: `frontend/renderer/index.html`
- Modify: `frontend/renderer/styles.css`
- Test: `frontend/tests/renderer.test.mjs`

- [ ] Add failing style-contract tests for the gothic visual hierarchy, core icon labels, theme persistence, focus visibility, and empty/loading/error states.
- [ ] Consolidate duplicate overrides into component-level tokens and styles while preserving selectors required by current tests and behavior.
- [ ] Complete the refined dark-plum brand, consistent type/spacing/surfaces/status colors, and purposeful component feedback.
- [ ] Run focused tests and the full renderer suite.

### Task 3: Motion, effects, and layout

**Files:**
- Modify: `frontend/renderer/appearance.js`
- Modify: `frontend/renderer/styles.css`
- Test: `frontend/tests/renderer.test.mjs`

- [ ] Add failing reduced-motion, visibility, layout-width, and overflow tests.
- [ ] Bound particles and lighting, pause effects while hidden, and keep readable contrast over custom backgrounds.
- [ ] Verify the minimum 980px layout and the toggleable chat drawer at intermediate widths.
- [ ] Run focused tests and the full renderer suite.

### Task 4: Completion audit and packaged UI

**Files:**
- Build: `frontend/release/infliction.exe`
- Modify: `docs/superpowers/plans/2026-11-23-infliction-ui-v2.md`

- [ ] Visually inspect the full set of navigation groups, context menus, appearance controls, editor, and chat in Electron.
- [ ] Build the portable release after source work is done and verify timestamp, size, SHA-256, packaged assets, and launch.
- [ ] Copy only the verified build to its intended distribution location and verify the copied hash.
- [ ] Re-audit every UI 2.0 acceptance criterion against current source, tests, and runtime evidence; record anything still open.
