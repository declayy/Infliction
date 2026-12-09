# Infliction Appearance Customizer

## Intent

Let the user shape Infliction's visual identity instead of being locked to its built-in plum palette. Keep the gothic default, but allow each named color token, background image, major surface opacity, and common edge treatment to be customized and persisted locally.

## Current state

- Renderer preferences are stored in `localStorage` under `infliction.settings`.
- Core colors are CSS custom properties in `frontend/renderer/styles.css`; multiple colors are repeated as literals in component rules.
- Monaco's `infliction` theme is separately hard-coded in `frontend/renderer/app.js`.
- Settings expose two atmosphere checkboxes, but no palette, background, transparency, radius, or border controls.
- Electron CSP allows `data:` images, so a resized local image can be stored without enabling arbitrary file URLs.

## Requirements

- Add presets for the existing gothic palette, monochrome, and blood/plum. Preset selection updates the editable color tokens and persists.
- Expose color inputs for all root palette tokens used by the renderer: six base surfaces, five violet accents, four text colors, two blood accents, two line colors, and the two status colors.
- Apply palette changes immediately to the DOM and Monaco. Re-register and select Monaco's existing theme name so open editors update without recreation.
- Allow importing PNG, JPEG, and WebP background art, resizing it locally to a bounded 1920x1200 image and a bounded data URL before saving. Reject unreadable, unsupported, empty, or oversized files and keep the prior image if import fails.
- Add a clear-background action and a background dim/opacity control.
- Add independent opacity sliders for sidebar, editor shell, and chat surfaces so the chosen image can show through without reducing text opacity.
- Add adjustable common border thickness and corner radius controls.
- Persist all appearance settings locally; validate loaded values and fall back to defaults for malformed storage.
- Preserve no-network behavior for image import, reduced-motion behavior, and renderer performance.

## Scope

- Modify `frontend/renderer/index.html`, `frontend/renderer/app.js`, and `frontend/renderer/styles.css`.
- Add renderer tests in `frontend/tests/renderer.test.mjs`.
- Do not add a backend or a new runtime dependency.

## Acceptance

- Selecting each preset updates the UI and Monaco; choosing an individual color overrides that token and survives reload.
- Background images apply immediately, survive reload, clear cleanly, and cannot exceed the defined size/dimensions.
- Each area opacity changes only its target area; slider controls never fade text or editor contents.
- Border thickness and radius apply immediately and persist.
- Malformed saved settings do not prevent renderer startup.
- Relevant renderer tests pass, and the packaged app receives a successful build.
