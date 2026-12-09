# Infliction Appearance Customizer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give users persistent control over Infliction's palette, background image, surface opacity, and border treatment.

**Architecture:** Keep settings in the existing local renderer settings object. Add a small appearance module that validates, applies CSS variables, updates Monaco, imports and bounds background images, and owns the appearance control bindings; `app.js` initializes it and keeps its existing settings flow. Existing vanilla JS, Electron and DOM/CSS are retained.

**Tech Stack:** Electron, vanilla JavaScript, CSS custom properties, Canvas image resizing, Node renderer tests with happy-dom.

**Spec:** `docs/superpowers/specs/2026-11-23-infliction-appearance-customizer.md`

## Global Constraints

- Preserve the existing gothic palette as the default.
- Image input accepts PNG, JPEG and WebP only, max source size 16 MiB, resized dimensions no larger than 1920x1200, and stored data URL no larger than 1.5 MiB.
- Keep image processing local; do not add network requests or dependencies.
- Keep surface opacity separate from child/text opacity.
- Continue honoring `prefers-reduced-motion` and existing persistent settings.

## Review Focus

- Malformed saved palette/slider/image values must fall back without blocking startup; pin in palette normalization test.
- Corrupt or oversized image imports must leave the previous image unchanged; pin in import failure test.
- Theme updates must reach Monaco after startup and later editor creation; pin in Monaco theme registration test.
- Surface opacity must not change text opacity; pin in CSS style contract test.
- Reset/preset/custom changes must persist after renderer reload; pin in renderer persistence test.

---

### Task 1: Appearance state and live palette application

**Files:**
- Create: `frontend/renderer/appearance.js`
- Modify: `frontend/renderer/index.html`
- Modify: `frontend/renderer/app.js`
- Modify: `frontend/renderer/styles.css`
- Test: `frontend/tests/renderer.test.mjs`

**Interfaces:**
- `window.InflictionAppearance.create({ settings, persistSettings, getMonaco })` returns `{ initialize(), apply(), bind() }`.
- Settings are stored under `settings.appearance` and normalized against frozen default/preset token maps.

- [x] Add failing tests for preset selection, token color application, malformed values, and Monaco update.
- [x] Run the focused tests and confirm the expected failures.
- [x] Add the palette presets and token normalization in `appearance.js`.
- [x] Render compact, grouped controls in a collapsed appearance section in `index.html`.
- [x] Apply token variables and update Monaco's theme definition from the active settings.
- [x] Wire initialization and controls from `app.js`, preserving the existing `localStorage` contract.
- [x] Run focused tests and the complete frontend suite.

### Task 2: Bounded local background image and per-area surfaces

**Files:**
- Modify: `frontend/renderer/appearance.js`
- Modify: `frontend/renderer/index.html`
- Modify: `frontend/renderer/styles.css`
- Test: `frontend/tests/renderer.test.mjs`

- [x] Add failing tests for background selection, clear, invalid input, size cap, independent area opacity, borders and radius persistence.
- [x] Run the focused tests and confirm expected failures.
- [x] Resize and encode imported images locally; enforce source, dimension, and encoded-size limits before updating settings.
- [x] Apply the background image and per-area opacity through bounded CSS custom properties.
- [x] Add border thickness and radius controls that update common component edges without altering layout height unexpectedly.
- [x] Run focused and complete frontend tests.

### Task 3: Packaged build verification

**Files:**
- Build: `frontend/release/infliction.exe`

- [ ] Run the portable Windows build.
- [ ] Verify exit status, file timestamp, size, and SHA-256.
- [ ] Confirm the packaged renderer contains the appearance module and that the desktop copy matches the verified build.

