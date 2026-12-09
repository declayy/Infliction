# Infliction UI 2.0 Design

## Intent

Make Infliction feel like a coherent, polished AI coding workspace instead of a crowded collection of controls. Preserve the existing dark gothic identity while improving readability, navigation, discoverability, interaction feedback, and visual depth. Complete missing contextual actions so common work is available where users expect it.

## Current findings

- The Electron renderer uses plain HTML, CSS, and one 4,993-line `app.js`; `index.html` has 680 lines and `styles.css` 2,072.
- The activity rail exposes 17 panels as mostly unlabeled icons. The top toolbar also places unrelated actions side by side.
- CSS has a second appended polish block that redefines existing selectors. Full-screen turbulence, a vignette, multiple gradients, blur surfaces, and continuous pulsing already add visual noise and rendering cost.
- Only project rows have a real context menu. Explorer file right-click currently selects and opens the file; tabs, chat messages, and other relevant surfaces have no context actions.
- Existing interaction and functionality tests live in `frontend/tests/renderer.test.mjs`; theme preferences already use `localStorage`.

## Goals

- Establish clear hierarchy for project navigation, editor work, agent controls, and secondary tools while retaining every existing feature.
- Add useful, consistent right-click menus for explorer files/folders, editor tabs, chat messages, and projects, with keyboard equivalents and correct focus/escape behavior.
- Give the brand a deliberate identity: a custom scalable mark, consistent iconography, typography, spacing, surfaces, status colors, and meaningful empty/loading/error states.
- Add multiple selectable color themes. Default: refined black/plum with violet and restrained magenta highlights; include at least two contrasting dark palettes.
- Expose a custom appearance editor: every renderer palette token can be changed, a local background image can be imported, major areas have independent opacity, and border weight/corner rounding can be adjusted.
- Add purposeful transitions, hover/focus feedback, subtle ambient particles, and layered lighting. Effects must pause when hidden, remain bounded in work, and honor `prefers-reduced-motion`.
- Make the visual system responsive to the existing minimum window size and usable with mouse, keyboard, and screen readers.
- Keep the UI responsive on the target PC; avoid always-on heavy blur, filters, and particle work.

## Non-goals

- Changing agent prompts, model routing, APIs, filesystem behavior, or backend policy.
- Replacing Electron, Monaco, or the renderer with a new framework.
- Removing existing panels or changing their underlying capabilities.
- Adding decorative motion that competes with editor text or chat streaming.

## Approaches

1. **Rebuild the existing renderer in place (selected).** Keep Electron, vanilla JavaScript, Monaco, and existing UI contracts; redesign the shell and component styling, consolidate design tokens, and add one shared contextual-menu system. This delivers a broad visual and functional upgrade while containing regression risk.
2. **Migrate the renderer to a component framework.** This could make the large renderer easier to divide later, but changes runtime/build/test assumptions and would create unnecessary risk across already-working agent flows.
3. **Apply a visual skin only.** This is quicker but leaves the crowded navigation and missing right-click interactions unresolved.

## Design direction and constraints

- Preserve Infliction's black/plum/violet brand as the default and add selectable theme variants in Settings.
- Replace the append-only CSS override approach with an organized token and component style structure; retain stable IDs and event contracts where possible so existing tests and behaviors survive.
- Regroup the 17 tool areas under four selectable groups—Workspace, Agent, Review, and Tools—with Settings pinned separately; group selection lists its panels in the sidebar, and a visible More/overflow entry keeps secondary panels one selection away. Keep all current panels reachable.
- Use one accessible context-menu primitive for mouse and keyboard invocation. Menu items operate on the exact target captured at open time, position inside the window bounds, and close on escape, outside click, scroll, resize, or completed action. Opening focuses the first enabled item; arrow keys move focus, Enter/Space activates, and dismissal restores focus to the invoker or its nearest surviving control.
- Explorer menus expose actions valid for the selected node (open, new file/folder, copy path, rename, delete, refresh/reveal where supported). Tab menus expose close, close others, save, copy path, and review where supported. Chat menus expose Copy message for user and assistant messages, and Copy code for code blocks; they do not alter or resend conversation history. Project menu retains open, repair, rename, and delete.
- Particle and ambient effects use a small capped canvas or CSS-only layer, are disabled when the window is hidden, and stop for reduced-motion preference. No per-frame layout reads or expensive SVG turbulence.
- Keep the chat docked at wider widths; between 980px and 1,199px it becomes a toggleable overlay/drawer so the editor retains a usable minimum width. Sidebar remains collapsible.
- Use consistent inline SVG icons rather than platform-dependent emoji/glyphs for core navigation and actions.

## Acceptance criteria

- Every current panel and top-level action remains reachable and keeps its current behavior.
- Explorer right-click opens a contextual menu instead of opening the file; mouse and keyboard invocation both work for explorer, tabs, chat messages, and projects.
- Context menus cannot escape the viewport, keep keyboard focus, dismiss predictably, and invoke the correct target after rerender or selection changes.
- Theme selection persists across restart and applies to both Infliction chrome and Monaco.
- Custom color tokens persist and apply across renderer accents, status colors, atmosphere effects, and Monaco.
- Background images are locally resized and bounded, persist across restart, can be removed, and never require a network request.
- Sidebar, editor, and chat surface transparency are independently adjustable without fading their text/content; border weight and common corner treatment persist.
- Motion respects reduced-motion settings and does not run particle work when the window is hidden.
- Desktop layouts work at the 980px minimum width and larger sizes without clipping essential actions or editor/chat content.
- Existing frontend tests pass; add focused renderer tests for menus, themes, focus, and reduced-motion behavior, then visually inspect the packaged build.

## Left to the builder

- Exact names and palette values for the secondary themes, provided contrast remains accessible.
- Exact panel ordering within the four navigation groups, provided Workspace, Agent, Review, Tools, Settings, and every current panel remain discoverable.
- Motion timing and particle density within the performance limits above.
