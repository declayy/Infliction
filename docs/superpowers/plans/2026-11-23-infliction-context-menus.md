# Infliction Context Menus Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Provide consistent, target-bound mouse and keyboard context menus for Explorer nodes, tabs, chat messages/code, and projects.

**Architecture:** Add a small renderer module that owns accessible menu DOM, keyboard movement, dismissal, focus restoration, and viewport placement. Keep each surface's actions in `app.js`, passing captured paths, project IDs, tab paths, or message nodes into the shared menu.

**Tech Stack:** Electron renderer, vanilla JavaScript, CSS, Node test runner, happy-dom.

**Spec:** `docs/superpowers/specs/2026-11-23-infliction-ui-v2-design.md`

## Global Constraints

- Reuse the existing Electron, vanilla JavaScript, Monaco, and renderer test setup.
- Every menu action operates on the exact target captured when it opened.
- Keyboard invocation supports the Context Menu key and Shift+F10.
- Menus dismiss on Escape, outside click, scroll, resize, and action completion.
- Explorer right-click must not open a file.
- No new dependencies or network requests.

## Review Focus

- Right-clicking a file must not open it; test that no file GET occurs.
- Actions must stay attached to the clicked item after rerender; test non-active tab save and captured Explorer path.
- Disabled items must not receive focus; test arrow navigation around them.
- Chat code copy must copy the selected block, not the whole message; test exact copied contents.
- Closing via Escape must restore focus to the invoker; test active element.

---

### Task 1: Shared accessible menu primitive

**Files:**
- Create: `frontend/renderer/context-menu.js`
- Modify: `frontend/renderer/index.html`
- Modify: `frontend/renderer/styles.css`
- Test: `frontend/tests/renderer.test.mjs`

**Interface:** `window.InflictionContextMenu.create({ document, window })` returns `open({ label, invoker, x, y, items })`, `close(restoreFocus)`, `element`, and `isOpen()`.

- [x] Write and run the failing menu focus, positioning, keyboard, and dismissal tests.
- [x] Implement one menu host, enabled-item arrow/Home/End navigation, Escape, focus restoration, bounds placement, and dismissal on outside click, scroll, and resize.
- [x] Load the module before `app.js` and add gothic menu styling.
- [x] Run focused primitive tests.

### Task 2: Explorer and tab actions

**Files:**
- Modify: `frontend/renderer/app.js`
- Test: `frontend/tests/renderer.test.mjs`

- [x] Write and run failing tests for Explorer right-click, target-relative create, tab actions, exact non-active tab save, and path copy.
- [x] Replace the Explorer right-click open behavior with a target-bound menu for open/expand, create, copy path, rename, delete, and refresh.
- [x] Add the tab menu for close, close others, save, copy path, and self-review.
- [x] Verify mouse and keyboard invocation and exact action targets.

### Task 3: Chat and project actions

**Files:**
- Modify: `frontend/renderer/app.js`
- Test: `frontend/tests/renderer.test.mjs`

- [x] Write and run failing tests for message copy, code-block copy, and project menu content.
- [x] Add keyboard accessible message menus with code-block-specific copy.
- [x] Move project actions onto the shared menu while preserving open, repair, rename, and delete behavior.
- [x] Run focused and complete frontend tests; visually verify the renderer.
