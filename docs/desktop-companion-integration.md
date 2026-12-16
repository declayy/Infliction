# Desktop companion: code audit and integration plan

## Desktop AI Companion reference

The public [itch.io product page](https://dokk75.itch.io/desktop-ai-companion) describes a Windows always-on-top overlay, screen vision, long-term conversation memory, imported VRM and premade Live2D avatars, local/cloud LLMs, per-character TTS, and voice cloning. Those are publicly described product behaviors; the page does not expose the app's avatar implementation or source code. The integration therefore matches these user-facing behaviors using Infliction and GC's existing code, rather than claiming access to private internals.

## Product direction

Infliction is the desktop work surface and orchestration layer; GustavosCompanion (GC1/GC2 in the conversation) is the existing embodied companion runtime. The desired experience follows the supplied Astra screenshot: a persistent, expressive desktop character beside a capable workspace, with chat and voice as direct controls. Astra is a product/UX reference only. Infliction now owns an embedded VRM renderer and can display it in a separate transparent always-on-top window; the editor remains the full workspace.

## Repository findings

| Project | Runtime and structure | Useful capabilities | Integration role |
| --- | --- | --- | --- |
| Kuro | Python/PySide6; separated brain, providers, memory, tools, voice, activity and cat rig | Multi-provider failover, tool loop, reminders/focus, memory, local voice, safe approval boundary, procedural 2D pet | Interaction patterns and a lightweight fallback avatar |
| Avatar (ARPAHLS) | Electron/React/Three.js; VRM renderer, motion deck and local agent bus/MCP | VRM/VRMA, avatar catalog and switching, expressions, environments, loopback commands | Reference for renderer/agent protocol boundaries |
| Desktop Kanojo | Python/PySide6 + Live2D/WebView; router, layered memory, perception and voice modules | Local model routing, episodic/semantic recall, screen-awareness controls, expression mapping | Reference for privacy-aware proactive awareness and layered memory |
| Mana | Tauri/React + Node/C# components; local model and media adapters | Local Whisper/llama.cpp, voice interruption, image-aware chat, Live2D and VRM | Reference for local-first provider adapters and multimodal pipeline |
| CapriCore | Electron; isolated renderer, controllers, local model/memory, worker processes and avatar modules | Capability-bound screen capture, approvals/action journal, reminders, desktop actions, avatar reactions | Reference for process boundaries, recovery and privilege controls |
| OpenMimicry | Modular Python core with React/TypeScript + Tauri desktop adapters | Stable contracts between LLM, memory, tasks, vision, voice and avatar engines | Reference for keeping integrations swappable |
| Infliction | Electron renderer + FastAPI backend; provider router, Ollama/local models, streamed agent/tool loop, workspace tools, MCP and project memory | Strong existing coding agent, controlled tools, local-first providers, project context, reflection and research | Primary desktop shell and orchestration brain |
| GustavosCompanion | WPF .NET 10 host + Unity 3D player; C# brain, memory, relationship, character, voice, RAG and tool services | Existing VRM/DAZ rendering, character config, emotion, pose, outfit, scene and lip-sync controls | Existing embodied companion and avatar runtime |

### Important implementation details found in GC

- `Companion3D` owns the Unity lifecycle and forwards ViewModel events to `UnityBridge`.
- `UnityBridge` launches the Unity player, embeds its HWND, and sends newline-delimited JSON through the `GustavosCompanion3D` named pipe.
- Unity's `PipeServer` dispatches those JSON lines on the main thread. `CompanionEntry` handles commands such as `loadVrm`, `setEmotion`, `setOutfit`, and scene/pose changes.
- `CompanionToolService` already describes a broad set of companion actions for Ollama tool calling. GC already has character creation, pose and morph libraries, relationship/memory services, STT/TTS, and audio-amplitude lip sync.
- The clean integration seam is therefore above the existing pipe: Infliction calls a narrow local bridge hosted by the GC WPF process; GC keeps ownership of Unity and its renderer.

### Important implementation details found in Infliction

- The agent receives tool schemas and dispatches through the validated `ToolRegistry` in `backend/tools.py`.
- `analysis_policy.py` classifies mutating tool calls and provides a per-action read-only exception. This allows companion status to stay read-only while avatar changes remain an explicit mutation.
- The FastAPI backend is already local to the desktop app. The Electron renderer communicates with it through its existing API, so no renderer-to-Unity or renderer-to-arbitrary-process privilege is needed.

### Current Infliction-first integration status

- Infliction probes GC's loopback bridge at `127.0.0.1:8378`. When GustavosCompanion is running and Unity is ready, status and avatar commands route to GC; otherwise the embedded Infliction VRM viewer remains available. GC morph/material/outfit/avatar capabilities are normalized for Infliction's agent and UI. `INFLICTION_GC_BRIDGE_URL` can select another loopback port.
- The Companion panel's `GC starten` action checks for an existing GC bridge, then lets the user choose the published WPF executable once and remembers its path. It starts that app with its own directory as the working directory, allowing GC to start its colocated Unity player. The GC runtime remains an external prerequisite and is not bundled into Infliction's installer yet.

### Local model profiles

- The llama.cpp settings provide direct profiles for the user's Qwen4 35B A3B Abliterated UD Q3 K XL and Gemma4 12B QAT Uncensored Balanced Q4 K M GGUF files under `C:\AIModels`, including each profile's matching vision projector. The llama-server executable remains under `F:\AIModels\llama.cpp\b13357`. Selecting a profile fills in the model and projector paths; both use llama.cpp tool calling for companion actions. The original model files on `F:` are left in place.
- The Qwen profile requests llama.cpp's built-in `draft-mtp` speculative decoding with a maximum of three draft tokens. The backend validates the option and refuses it if the selected server build does not expose the corresponding CLI flag. Gemma starts without speculative decoding. These profiles use one llama-server at a time; when the selected profile differs from the model already running in Infliction's llama.cpp runtime, Infliction stops that runtime and starts the selected profile.
- The runtime binary is installed under `F:\AIModels\llama.cpp\b13357`. Qwen's two model shards together exceed the machine's 12 GiB VRAM, so llama.cpp's automatic layer fitting must leave some weights in system memory. Gemma is the smaller alternative. The profile defaults are operational starting points, not a guarantee of a particular generation speed or image-vision quality.

### Prompt-driven avatar generation slice

- Infliction vendors the browser build of Ara 3D Gen 0.29.1 and its data package in the companion viewer, including the MIT notice and asset acknowledgements. The viewer calls Ara's `createCharacter()` API, turns the generated character into a GLB, saves it under Electron `userData/companion-avatars`, and reloads it on later launches. The generator data and worker are local, so avatar generation does not need a first-run network fetch. An offline Electron smoke test verifies generation, clothing restoration and cloth settings.
- The agent command `avatar.generate` is routed to Infliction's embedded viewer even when the GC bridge is available, since the GC Unity runtime does not consume this generator's jobs. It accepts a preset or Ara character/params object and optional generation options. The viewer returns the resolved parameter set in `capabilities.generator.currentCharacter`, so later prompt edits can retain the unchanged settings. The command waits up to four minutes for generation.
- The viewer can load both VRM and generic GLB files. For GLB it plays embedded clips, discovers Mixamo-style bones for learned keyframe motions, applies common ARKit face morphs for expressions, and retains existing material/morph controls. Avatar switching remains a prompt/tool action; no parameter sliders were added.
- The generator is a practical first pipeline for prompt-to-rigged-character creation, body-shape parameters and wearable clothing choices. It is not equivalent to unrestricted anatomy: Ara's supplied base model has neutral anatomy and does not provide complete genital geometry. It also cannot create arbitrary new garment meshes from prose; its supported outfit catalogue/schema limits the generated look. Reference images are measured locally to initialize Ara's shape, then the generated avatar receives a second silhouette and optional skin-tone fit. Images are not passed into Ara as a direct image-to-mesh input. These remain explicit implementation gaps.
- The shared command surface includes GC `avatar.pose` and `avatar.scene` commands alongside model selection, customization, outfits, expressions, learned motions and desktop mode. GC retains ownership of Unity, WPF lifecycle, VRM/DAZ import, character persistence, and TTS-linked lip sync.
- The Companion sidebar embeds GC's VRM WebGL viewer and its vendored Three.js/three-vrm modules. It no longer needs a running GC process to display a selected `.vrm`.
- Electron opens VRM files through a filtered native picker, persists the selected path under the app's user-data folder, and reloads it when the IDE or desktop overlay opens. The file stays local.
- Infliction includes GC's existing `yuki.vrm` as a first-run fallback model; the user's own selected VRM takes precedence. A local GLB inspection found face/body/hair meshes, 50+ facial morphs, named clothing materials, and a VRM 1.0 extension in that file. The supplied Live3D WebP remains an image reference, not a rigged model file.
- The desktop view is a frameless transparent, always-on-top BrowserWindow. It shows the avatar with a compact top control strip, prompt input, image picker, microphone input, and a return-to-IDE button. Prompt and voice input use Infliction's existing agent/model route.
- The Companion Studio and desktop strip can attach a one-time screenshot of the primary display to the next prompt. Capture is triggered only by the user's button press and the image uses Infliction's existing selected-model chat route; there is no background screen capture.
- The normal Infliction Companion panel also contains a dedicated prompt-driven Avatar Studio field with image and microphone controls; it sends the same agent request without adding avatar sliders.
- The backend has an in-process request/ack queue so the existing `companion_control` agent tool can address the embedded viewer. Implemented commands cover VRM switching, expression presets, actual model morph targets and material names, saved keyframe motions, and desktop mode.
- The viewer reports the morph, expression, material, and name-detected outfit groups it finds in the loaded model. This is the real boundary of appearance edits today: body shape can only change where the selected VRM supplies matching blend shapes; colors can only change on its materials; outfits switch only when the VRM carries separate, appropriately named clothing meshes. This slice does not generate new mesh topology.
- The viewer also reports exact detected garment mesh/material names as `garmentMeshes`. `avatar.visibility` accepts only these reported names and toggles their visibility from chat/voice commands; the override persists in the shared local origin and is reapplied after model loading and outfit-preset changes. The FastAPI command schema, agent tool, renderer and viewer all include this command. This requires correctly named garment meshes/materials in the imported model.
- The viewer stores learned motion keyframes in IndexedDB (with the prior localStorage library as fallback) and interpolates named humanoid bone rotations. The agent can turn ordered image/video references into 2–10 keyframes; each frame may also carry cumulative root translation from the first frame in avatar-height fractions, which the viewer maps to the active model's Hips position. The renderer acknowledges `avatar.learn_motion` only after persistence succeeds and updates the capability list before the agent can issue a follow-up play command. This is model-mediated pose estimation from visual references, not a dedicated pose-estimation/Mocap model or a trained motion model.
- The Companion Studio can import local BVH motion-capture files with Three.js r168's BVHLoader. It samples clips up to 60 seconds at up to 24 frames per second (120 poses), maps common BVH bone names to VRM Humanoid names, stores the motion in the same local library, and makes it available to `avatar.play_motion` by name. BVH rotations remain quaternions and are composed with the avatar's captured starting pose, avoiding Euler-axis addition artifacts. Root translation is sampled relative to the first frame and scaled by source-to-avatar height onto the avatar's Hips node; the starting position is restored when playback ends. Mapping assumes BVH and VRM local bone axes are sufficiently aligned, so clips with different coordinate conventions still need explicit retarget calibration. BVH import is a separate motion-file path; sampled video frames can also be interpreted by a vision-capable agent into lower-fidelity keyframes as described above.
- When both runtimes are available, GC is the initial default. A successful `avatar.set` or `avatar.generate` selects the runtime that loaded the avatar; subsequent shared commands follow that selection. GLB, generated avatars and root-motion clips use Infliction, while Unity bundles use GC. A locally stored motion or garment target can also route to the embedded viewer by capability. `status` reports `activeRuntime` and both capability sets. GC-only pose/scene commands require the GC avatar to be active.
- The overlay's browser speech input depends on the SpeechRecognition API exposed by the packaged Chromium build. Packaged speech input still needs an end-to-end runtime check.
- Infliction's chat vision request now accepts ordered batches of up to 8 reference images (32 MiB combined), enabling a prompt to describe motion across selected frames before the agent produces the bounded keyframe sequence.
- The Companion Studio and desktop overlay also accept local MP4, WebM and QuickTime clips up to 64 MiB/120 seconds. The renderer samples up to eight frames, scales them to at most 1280×720, and sends them through the same local-only vision flow. Images and clips selected together are queued sequentially to preserve frame order; reservation counters are released per clip even when decoding fails. This is visual reference support, not a dedicated pose-estimation/Mocap model.

## Source-level feature notes

These are architectural notes from the checked-out source, intended to guide the integration. They distinguish shipped/working paths from optional or explicitly incomplete modules.

### Kuro

- **Layout:** `app/brain.py` drives conversation/tool turns; `providers.py` adapts model APIs; `memory.py` owns persistent local recall; `tools.py` centralizes actions; `controller.py` and `launcher.py` own app lifecycle; `voice.py` owns speech; `features.py` gates optional modes. UI pieces live under `app/ui/`.
- **Avatar:** The cat is drawn procedurally from a small rig rather than loaded as an arbitrary character asset. `cat_rig.py` owns bones/IK/locomotion and spring motion; the rest of the UI renders the pet, HUD and radial actions. This is a practical lightweight fallback when Unity/VRM cannot start.
- **Assistant:** Provider failover, streaming output, local/cloud speech, screen/document scans, timers/reminders, study and focus modes, daily briefing and tool loops are arranged around a single local assistant. User-sensitive desktop actions have an approval boundary; the design is useful for action governance, not for copying the exact pet implementation.

### Avatar (ARPAHLS)

- **Layout:** Electron main process owns the desktop window and local services; React/Three.js owns the VRM scene. Motion assets and avatar rendering are separated from the command surface. `electron/agent-bus.cjs` and `mcp-server.cjs` form a local control adapter.
- **Avatar:** Real VRM models, VRMA clips, lighting and environment are first-class. Catalog selection and VRoid Hub flows are separate from renderer state. Lip sync follows audio amplitude and should not be mistaken for phoneme-level visemes.
- **Control:** Commands use a loopback-only local bus for state, avatar, animation and environment operations. This is the closest design analogy to connecting Infliction to a separately hosted GC runtime.

### Desktop Kanojo

- **Layout:** Qt owns the native window and settings; `core/brain/router.py` separates model/provider decisions; `core/memory/` separates working context, episodic/vector retrieval and durable facts; `core/voice/` and `core/perception/` isolate audio and screen capture; `live2d/` hosts the character presentation.
- **Avatar:** Live2D expressions are mapped from emotion state; presentation is driven by assistant state rather than a free-form render command.
- **Assistant:** Screen awareness runs on a schedule but includes privacy controls such as blocklists and a visible capture indicator. The design lesson for Infliction is that awareness needs explicit controls and visible state, not silent capture.

### Mana

- **Layout:** The repository carries a large transition from a Windows-native launcher toward Tauri/React and a local Node service. The v2 architecture splits desktop UI, backend API, model providers and plugins. The repo also retains older WinForms material, so a path in the tree is not proof it is part of the current shipped runtime.
- **Avatar and media:** Live2D and VRM are supported as presentation options; local Whisper transcription, local model serving, TTS, interruption/barge-in and image-aware chats are adapter-shaped. Screen vision uses a captured image and feeds the regular model/session route.
- **Integration lesson:** Keep providers behind adapters and define which local service owns model sessions. Do not start a second local model server just because an avatar runtime has its own one.

### CapriCore

- **Layout:** Electron's renderer is sandboxed and invokes narrow IPC; controllers own stateful tasks, worker processes own selected media/automation work, and local stores own memory/knowledge. The repo is large and actively changing, so its architecture documents are essential to understand ownership boundaries.
- **Avatar:** A layered sprite/avatar system supports reactions, roaming, teleports, petting and voice/music responses. Avatar commands are separated into catalog, motion protocol, composer and desktop command modules.
- **Assistant:** It combines local models, optional cloud providers, persistent memory, reminders, workflow recording and computer actions. Screen capture and higher-impact actions use leases/capabilities, visible indicators, explicit grants/approval, Escape cancellation and action journaling. This supports adopting a narrow privilege model in Infliction rather than placing raw desktop access in the renderer.

### OpenMimicry

- **Layout:** Core contracts/adapters separate LLM, memory, tasks, vision, avatar and voice services. Python owns core runtime components; Tauri/React provides the packaged desktop client. The design emphasizes interchangeable engines and explicit contracts.
- **Avatar and maturity:** Sprite2D with the validated Ollama/OpenRouter routes is the stable path in the checked-out release. Three.js/VRM, Unity and other adapters exist, but repository documentation marks some of these as not yet validated end-to-end. Treat adapter presence as an extension point, not proof of complete feature parity.
- **Integration lesson:** A shared contract can make GC the first avatar adapter while leaving a later renderer migration possible without rewriting Infliction's agent.

### Infliction

- **Layout:** Electron main/preload/renderer handles app lifecycle, IPC and the IDE; FastAPI is the local API; `backend/agent.py` orchestrates streamed model/tool turns; `backend/providers.py` and `ollama_client.py` route to models; `backend/tools.py` defines schemas/handlers and `tool_registry.py` validates them. `mcp_client.py` adapts external tool servers. Project memory and workspace tools remain within Infliction's current architecture.
- **Visual system:** The current shell has a left activity rail/sidebar, central editor/workspace and right agent chat, with dark appearance presets and strong red accenting in the supplied screenshot. Companion controls now live in that same activity/panel system; the code editor layout and main visual hierarchy stay intact.
- **Integration lesson:** Treat companion avatar actions as a domain tool with a small schema and validate on both Infliction and GC. Keep filesystem and desktop action permissions in existing Infliction policy paths.

### GustavosCompanion (GC1/GC2 reference checkout)

- **Layout:** `Codebereich/GustavosCompanion.App` is the .NET/WPF host and service layer; `UnityCompanion/Assets/Scripts` owns VRM/DAZ runtime commands; the WPF `Companion3D` control starts and embeds the Unity player and forwards `MainViewModel` events. `GustavosCompanion.BrainServer` provides an additional C# chat path. `UnrealCompanion` in this checkout contains DAZ source assets rather than a buildable Unreal application.
- **Avatar:** GC already has VRM loading, DAZ loading, config/morphs/materials, outfit visibility, emotion, pose library, lighting/background and camera commands. Unity's `CompanionEntry` maps pipe messages to those features. Voice amplitude from WPF TTS can drive lip-sync.
- **Assistant and state:** WPF services split character cards, character configuration, memory/relationship state, emotion, embeddings/RAG, STT/TTS and image generation, but `MainViewModel` is very large and contains significant orchestration. The first combined version should call into existing GC capabilities, then gradually extract stable contracts rather than duplicate GC's chat and memory loops in Infliction.

## Implemented integration slice

1. GC's `Companion3D` now starts a loopback-only local TCP/HTTP bridge on `127.0.0.1:8378` when the 3D surface loads. It uses TCP rather than registering a privileged HTTP.sys URL.
2. The bridge exposes `GET /status` and `POST /command`, rejects browser-origin requests, bounds request size, and supports a narrow allowlist. Commands wait for Unity's pipe acknowledgement before returning success.
3. `status` reports the active avatar's actual mesh blend-shape names, material categories that match its materials, outfits supported by loaded garment meshes, and VRM/DAZ bundles in companion avatar folders.
4. `avatar.customize` validates morph names and material groups against that runtime report. Values are range-checked and the resulting changes persist through GC's existing character configuration service.
5. `avatar.set` loads an existing `.vrm`, `.bundle`, or `.unity3d` character. GC routes VRM files to UniVRM and DAZ bundles to its existing AssetBundle loader; the newly loaded character's capabilities are reported again.
6. Infliction has a `companion_control` agent tool and Companion sidebar panel. The panel is status/instructions only and preserves the existing IDE styling. The chat agent can issue the same commands from a user prompt or transcribed voice request.
7. GC's Avatar Studio now takes a natural-language prompt and sends it to the existing GC chat/voice agent. The old sliders/preset grids are hidden from the active Studio flow.
8. GC exposes `get_avatar_capabilities`, `set_material_color`, `set_avatar_model`, `learn_motion` and `play_motion` tools. `learn_motion` converts a described movement or ordered image sequence into bounded Humanoid keyframes, saves the sequence in Unity's learned-motion store, and plays it. Reuse it later through `play_motion`.
9. GC exposes `avatar.desktop_mode` through the Infliction bridge. It opens a compact, topmost avatar window with a prompt field and microphone toggle; returning restores the full GC window.
10. Avatar Studio accepts one or several local reference images. GC's existing Ollama vision route describes appearance or each ordered movement frame, then gives the observations to the avatar agent.

### Why the creator needed this change

- GC had two overlapping creator implementations. The active WPF panel used hard-coded face/body sliders and hair presets, while the WebView `CharacterEditor3D` contained another editor with a placeholder viewport and incomplete host message handling.
- The active panel sent `setMaterialColor` and `setHairStyle` commands, but Unity's `CompanionEntry` had no handlers for those commands. The Unity project also had no loaded modular `.glb` parts even though `CharacterService.ScanParts()` searched for them.
- Morph sliders used generic keys such as `bustSize` and `bodyHeight`; `CharacterConfigApplier` silently did nothing if the loaded model did not contain a matching blend shape.
- The runtime now reports actual blend shapes and matching materials. Agent commands are validated against that report, so they cannot claim a body change that the current model cannot perform.
- GC already had a natural-language one-shot movement interpreter (`[MOTION:]`) and a persisted pose path (`[NEWPOSE:]`/`LearnedPoseStore`/`PoseLibraryService`). The new `learn_motion` tool unifies those ideas for tool-calling agents and returns an immediately reusable named pose.

## Full combination plan

### Phase 1 — shared companion control

- Keep Infliction responsible for conversation, intent and workspace-aware context.
- Keep GC responsible for the character renderer, avatar loading, expressions, pose, scene, clothing, lip sync, and current character settings.
- Expand the bridge with `avatar.list`, `avatar.get`, richer command acknowledgements and readiness events. Do not have Infliction manipulate Unity internals directly.
- Add user-facing Companion panel in Infliction, with connection status, avatar picker, quick emotion/pose actions and compact chat. Reuse existing GC avatar library and profile metadata.

### Phase 2 — merge the two agent brains

- Introduce an `ICompanionRuntime`-style adapter contract in Infliction: status, avatar catalog, avatar command, speech, and optional memory operations.
- Add GC as an optional local runtime adapter; retain Infliction providers and tools as the primary model routing. GC's Ollama/BrainServer remains useful as a standalone mode and fallback.
- Consolidate duplicate memory into explicit scopes: Infliction project memory, GC user/relationship memory, and shared companion session summaries. Keep separate storage ownership and opt-in sync.
- Route emotions/poses from Infliction's final response metadata to GC so that the avatar reacts without the model needing to hallucinate arbitrary Unity commands.

### Phase 3 — voice and perception

- Select one active microphone/STT/TTS pipeline at a time. Reuse GC Whisper/Piper/EdgeTTS and lip-sync events through the adapter; preserve Infliction model/provider configuration.
- Make screen awareness opt-in, visibly indicated, scoped to approved windows, and never capture on a hidden background timer without an explicit setting.
- Reuse Infliction's existing vision and image-capable model route for user-requested screenshots. Send only the captured image/context to the selected model.

### Phase 4 — desktop companion polish

- Add transparent/always-on-top desktop mode, position and scale persistence, click-through toggle, multi-monitor placement, and taskbar/tray lifecycle.
- Add avatar packs and user-selectable renderer mode (Unity GC first; Three.js/VRM adapter later if desired).
- Use a command catalogue with capability metadata; desktop actions stay in Infliction's existing approval and audit system.
- Add crash recovery and clean shutdown across Electron, backend, WPF and Unity; ensure only the owner process launches/stops a runtime.

## API draft

Current request bodies:

```json
GET http://127.0.0.1:8378/status
```

```json
POST http://127.0.0.1:8378/command
{"command":"avatar.emotion","arguments":{"emotion":"happy","intensity":0.8}}
```

```json
POST http://127.0.0.1:8378/command
{"command":"avatar.set","arguments":{"path":"C:\\Avatars\\Mira.vrm"}}
```

The current bridge deliberately has no browser CORS support and binds only to loopback. Infliction calls it server-to-server. A future bridge version should add a per-session secret and explicit protocol version before exposing any richer controls.

## Known gaps in this first slice

- The bridge is hosted by the GC 3D control, so it only exists after GC's main window has loaded the 3D surface.
- The avatar catalog currently scans dedicated GC `Avatars` folders and returns names/paths; it does not yet generate preview thumbnails or import a file from an arbitrary folder into that catalog.
- Prompt changes can manipulate every blend shape and material category exposed by the active VRM/DAZ model. A prompt cannot invent new mesh topology or morph targets absent from that model. Truly arbitrary generated anatomy/clothing still needs a procedural/generative 3D authoring pipeline and compatible rigging.
- Clothing changes are effective when the loaded model has separately named garment meshes recognized by GC's `OutfitController`. A single combined VRM mesh with no clothing variants cannot switch garments by itself.
- Prompt- and image-driven movements are saved as named, timed Humanoid keyframe sequences. Root motion, foot locking, physics contacts, and motion capture fidelity still require a dedicated animation/IK pipeline.
- Infliction already provides a per-pixel-transparent, always-on-top Electron overlay with the embedded VRM/GLB viewer, prompt and voice controls. Embedding GC's native Unity viewport directly inside Infliction remains future work; GC's current WPF host displays Unity in a rectangular native window.
- GC routing requires the WPF app and Unity player to be running. Infliction can now launch a selected GC WPF executable, but it does not yet build or package the Unity/WPF runtime.
- The Unreal directory in the checked-out GC repository contains source assets but no Unreal project code; the current usable runtime is WPF + Unity.

## Local pose capture

The Companion panel's Pose Motion action imports a video or an ordered image
sequence using the bundled MediaPipe Pose Landmarker. Video is sampled at up to
10 frames per second, with a 60-second and 64 MiB limit. Image sequences accept
2–60 PNG, JPEG or WebP files up to 8 MiB each, sorted naturally by filename
and spaced 0.25 seconds apart. Processing runs locally in the renderer.

Captured motions are saved in the viewer's IndexedDB with a pose_ filename
prefix and can be requested through avatar.play_motion. The viewer retargets
visible torso, arm and leg directions to the loaded avatar's skeleton. Capture
supports one person and estimates screen-plane root movement. Occlusion,
camera movement and ambiguous depth can reduce accuracy. Finger articulation,
facial motion, joint twist and foot locking are not captured.

The bundled runtime is @mediapipe/tasks-vision 0.10.32 and the model is
Google's full Pose Landmarker. See the vendor NOTICE and LICENSE for sources.

## Local voice commands

The microphone button in Avatar Studio and desktop overlay records until
clicked again, or for at most 29 seconds. Infliction converts the recording
to mono 16 kHz PCM and transcribes it with whisper.cpp locally. The resulting
text is submitted to the same agent as a typed prompt.

The default Windows paths are
`F:/AIModels/whisper.cpp-v1.7.6/Release/whisper-cli.exe` and
`F:/AIModels/whisper.cpp-v1.7.6/ggml-base.bin`. Override them with
`INFLICTION_WHISPER_CLI` and `INFLICTION_WHISPER_MODEL` before starting
Infliction. Install the matching Windows release and a multilingual model
from https://github.com/ggml-org/whisper.cpp and
https://huggingface.co/ggerganov/whisper.cpp. Audio is processed locally and
temporary files are removed after transcription. Microphone permission is
required. Say or type `Freisprechen an` or `/handsfree on` to opt into
hands-free turns. Speech pauses end a recording automatically. Listening
resumes after the spoken reply finishes. Say `Freisprechen aus`, type
`/handsfree off`, or click the microphone to stop. Listening also stops when
the window is hidden. Detection uses audio energy and may need a quiet room.
Wake-word detection is not implemented.

Companion Studio and overlay replies are spoken using the installed Windows
speech synthesizer. Say or type `Stimme aus` or `Stimme an` to change this
setting. Normal IDE chat stays silent. The embedded avatar's mouth follows the
audio amplitude during playback. Code blocks are omitted and spoken replies
are limited to 1600 characters. Windows supplies the available voices.

## Desktop layout

Overlay mode covers the primary display's work area with a transparent
Electron window. A compact toolbar sits at the top. The avatar can be dragged
by its visible surface. The viewer performs a raycast and requests mouse
interaction over the avatar or toolbar. Outside these areas Electron is asked
to forward mouse movement and ignore clicks. Layout is stored locally.

The companion tool accepts `avatar.desktop_layout` with any of `x`, `y`
and `height`. Coordinates are normalized to the screen and height ranges from
0.2 to 0.9 of the screen height. The viewer keeps the model within the screen.
The browser raycast was tested with a VRM. Native Windows click-through and
dragging still require verification in the Electron window.

## Reference-based appearance

When a prompt asks to change an avatar's appearance, the renderer estimates
visible body and facial proportions from up to eight reference images locally.
It combines available measurements per feature using the median and supplies
bounded Ara modifier suggestions to the agent.

For direct execution, attach one or more images and send `/avatar-fit`. The spoken
phrase “Passe die Körperproportionen des Avatars an dieses Bild an” also
executes the fit. Infliction generates and saves an Ara avatar, then selects
the embedded runtime for subsequent commands. The fit starts from the last
Ara character configuration, or the default seed if none exists. A separately
imported VRM or GLB is replaced by the generated Ara avatar.

Body estimates require visible shoulders and hips in a roughly frontal pose.
Face close-ups can supply facial estimates independently. Use images of the
same character. Projected landmark distances can be biased by perspective,
clothing, expression and occlusion. Hidden anatomy, surface detail and clothing
geometry cannot be recovered from these measurements.

## Avatar state and gaze

Generated models are saved separately with their Ara parameters. Model-specific
materials, morphs, outfits and imported clothing selections are stored under
the app's user-data directory. New versions generated from an Ara character
inherit its preferences. Reopening an imported model restores its own settings.

Use `avatar.gaze` with `target` set to `camera`, `cursor`, `left`,
`right`, `up`, `down` or `away`. An optional `duration` in seconds
returns the gaze to the camera. VRM eye tracking requires a look-at component;
generic humanoid GLBs can use the head movement when a head bone is mapped.

Use `avatar.pose` to hold a pose. Supply `bones` with entries such as
`{"bone":"LeftUpperArm","z":63}` and optionally `duration` in seconds.
Angles are local XYZ degrees relative to the neutral pose. Missing axes
default to zero. Other held bones remain unchanged. Use `{"reset":true}`
to release all held bones. Poses are saved per model and are temporarily
overridden by playing motion clips. The VRM neutral idle has arms lowered.

Numeric settings have no sliders. Type or say `Setze Temperatur auf 0,7`,
`Setze Editor-Fläche auf 60 Prozent` or `Setze globale Rundung auf 12`.
The explicit form `/setting appearance.edge.topbar.width 2` also works.
Supported keys include `model.temperature`, `model.top_p`, `model.top_k`,
`appearance.radius`, `appearance.borderWidth`, `appearance.backgroundOpacity`,
`appearance.backgroundBlur`, `appearance.overlayOpacity`, `appearance.intensity`,
`appearance.surface.<sidebar|editor|chat|studio>` and
`appearance.edge.<explorer|editor|studio|topbar>.<width|radius>`.

## Imported rigged clothing

Ask the companion to wear a local, self-contained GLB with
`avatar.wear` and `{"path":"C:/Avatars/Jacket.glb"}`. The file must contain
skinned garment meshes and a humanoid skeleton with hips, neck or head, and
both upper arms. The viewer aligns the source bind pose to the avatar and
maps supported humanoid bones. Unmapped child bones follow their nearest
mapped ancestor. Geometry and fit still depend on the source garment.

Imported files are copied into the app's local wardrobe and worn items are
restored when an avatar loads. Use `avatar.unwear` with the ID or name from
`capabilities.wornGarments` to remove an item. A source containing a complete
character will also import its skinned body meshes, so export garments alone.
External textures and buffers are unsupported. Browser tests verified motion
and removal on VRM and motion on a generated Ara avatar. Electron import and
restart restoration remain to be tested end to end.

## Prompt-controlled studio scenes

Use `avatar.scene` with the embedded Infliction avatar. For example,
`{"preset":"dramatic","framing":"face","yaw":25,"background":"#123456"}`
changes lighting and camera framing. Presets are studio, warm, cool and dramatic.
Individual key, fill and rim intensities and their colors can be adjusted.
Camera yaw, pitch and distance are relative to the avatar. Set
`backgroundImagePath` to an absolute PNG, JPEG or WebP path to copy a
background into the local scene library. The image is a flat background.
Use `{"background":"transparent"}` to clear it or `{"reset":true}` to
restore defaults. Scene settings are saved per avatar. Desktop mode keeps
the background transparent.

### Local model startup

The default chat profile points to Qwen4. Select Gemma4 in the llama.cpp
settings to use the second profile. The selected local profile starts on the
first chat request when no llama.cpp server is running. If Infliction's
llama.cpp runtime is already serving the other profile, Infliction stops it
before starting the selected profile. Model loading can require substantial
RAM and time. The UI reports startup errors and keeps the unsent prompt
available for retry.

The Qwen4 profile runs the vision projector on CPU to conserve VRAM.
The Gemma4 profile uses GPU offloading by default. Both can be changed
in the llama.cpp settings before restarting the runtime.

Run `python backend/verify_local_llama.py --help` for the local readiness
and tool-call smoke test. On the available RTX 3060, Qwen4 with CPU
projector and MTP returned the requested tool call after 436 seconds.
Gemma4 with GPU projector returned it after 160 seconds. These runs
used an 8192-token context and tested text tool calls. Image inference
and sustained throughput were not measured.

### Speech-driven lip sync

Windows Speech supplies audio-relative viseme events alongside the WAV.
Infliction maps these to the five VRM vowel expressions and supported ARKit
mouth morphs on generic GLB models. Playback samples the timeline against
the audio context clock. If timed synthesis fails, the existing WAV and
amplitude-based lip sync remain available. Viseme mapping is approximate and
depends on the avatar's expression rig.

### Reference motion from chat and voice

Attach an ordered image sequence or a video and say “Mach diese Bewegung
nach” or use `/avatar-motion MyMove`. The embedded viewer estimates joints
locally, saves the motion and starts playback. Videos up to 120 seconds
are sampled at up to 15 frames per second with a 600-frame limit.
Camera-space landmarks are converted to avatar coordinates and a short
time window reduces video jitter. Occluded joints and depth translation
remain limited by the source footage. Image sequences use 0.25 seconds
per frame unless timestamps from the same video are available.

### Geometry sculpting

Use `avatar.sculpt` with `{"regions":{"hips":{"width":0.4},"nose":{"front":0.3},"leftThigh":{"thickness":0.2}}}`.
Only regions listed in `capabilities.sculptRegions` are available for the
loaded rig. Torso and face regions accept width, depth, front and back values
from -1 to 1. Limb regions accept thickness. Updates are relative to the
original mesh and merge with previous values. Use `{"reset":true}` to restore
the original geometry. Settings persist per avatar. Existing skinned clothing
is deformed with the body. Sculpting changes existing surfaces and does not
create missing anatomical topology or replace a rig.

### Fitting the current avatar to reference images

Attach one to eight images and use `/avatar-fit` or say
“Passe das Aussehen des Avatars an dieses Bild an”. A loaded compatible
avatar keeps its identity and rig. The local detector estimates visible
proportions, compares them with measurements of the current mesh and
updates supported sculpt regions. The agent also receives suggested
sculpt changes for broader appearance prompts.

Frontal, well-lit references work best. Clothing, perspective and stylized
features can affect estimates. Depth and hidden geometry are not inferred.
If the loaded rig cannot be measured, fitting reports the limitation.
With no avatar loaded, the command generates an Ara avatar from estimated
proportions, then measures the generated silhouette and applies supported body
or face sculpting and an optional skin-tone match. Each failed refinement is
reported, while the generated starting avatar remains available.
### Profile reference fitting

Reference fitting can combine frontal widths with torso depths estimated from side-view silhouettes. The local pose detector checks the shoulder orientation in world coordinates before interpreting a silhouette as a profile. Depth changes are applied to the existing chest, waist and hip geometry and saved with the avatar. Clothing, perspective and occlusion can distort estimates. Anatomical topology can be added to generated Ara avatars as described below.

Near-profile face landmarks also provide estimates of nose, lip and chin
projection. Existing avatars receive bounded geometry adjustments. New Ara
characters receive approximate starting modifiers. Front and profile images
can be combined. Perspective and landmark uncertainty affect these estimates,
and they do not reconstruct an exact facial surface.

### Anatomical topology in generated avatars

The generator supports four MHX2 anatomical meshes for adult Ara avatars. Use
`avatar.generate` with `anatomy` set to `penis`, `penis2`, `vulva`, or
`vulva2`. Set it to `none` to remove the mesh. Optional
`anatomyShape` fields `width`, `length`, and `projection` accept values
from -1 to 1. Partial edits retain the other settings.

Infliction builds a complete underlying body, fits the source topology and
transfers the requested clothing onto the same skeleton. The resulting GLB
contains the mesh and can be reopened independently. Medium detail and A-pose
are used for this generation path. Imported third-party models are unaffected.

The adapter uses the editable MHX2 assets and their retained notices under
`frontend/renderer/companion/vendor/mhx2`. The first run downloads the Ara
base pack from jsDelivr. The source meshes are finite variants. This does not
provide arbitrary anatomical reconstruction from a photograph or a complete
internal anatomical model.

### Reference skin color

When a reference image is provided for appearance matching, local face
landmarks can be used to estimate a visible skin color. The agent can apply it
with `avatar.customize` using `skinTone: "#RRGGBB"`. Set `skinTone` to
`null` to restore the original colors. The runtime adjustment retains the
original textures and is saved with the avatar preferences. Lighting, makeup
and image processing can affect the estimate. The adjustment is not baked into
the exported GLB. Use `npm run test:skin` in the frontend directory to check
texture preservation and reset with a generated avatar.
### Reference motion orientation

Pose capture also estimates pelvis and neck lateral axes from visible hips
and ears. Playback aligns these axes with the rig to preserve turns and head
tilts. Missing landmarks fall back to direction-only retargeting. The estimate
can be affected by occlusion and camera perspective. Run `npm run test:pose`
from `frontend` for the Electron rig playback check.
### Exporting the edited avatar

Ask the agent to export the current avatar to an absolute, new `.glb` path.
The `avatar.export` command writes visible geometry, current material colors,
textures and the skeleton. Existing files are never overwritten. MToon
materials are converted to standard glTF materials for portability. VRM
expression, spring-bone and other VRM-specific extensions are not preserved
in the GLB. The live avatar remains unchanged. Run `npm run test:export` from
`frontend` for the Electron round-trip checks.
### Finger poses and reference gestures

Use `avatar.pose` with `fingers:{left:{index:1,middle:0.5},right:0}`
to curl individual fingers. Values range from 0 to 1. Explicit joint rotations
can be supplied in `bones` and take precedence. Check `capabilities.poseBones`
for the joints available on the loaded rig.

Reference motion capture also runs the bundled MediaPipe Hand Landmarker and
associates detected hands with the body's wrists. Visible finger joints are
retargeted along with the body. Occlusion, small hands in the image and unusual
camera angles reduce accuracy. `npm run test:hand` checks the local models and
`npm run test:fingers` checks pose and motion playback in Electron. Set
`INFLICTION_HAND_TEST_IMAGE` to a local hand photograph to include image
detection in the hand smoke test.
### Reference facial expressions

Motion capture estimates facial actions alongside body and finger poses.
VRM avatars receive interpolated expression presets. Generic avatars with
matching facial morphs receive the detected individual coefficients.
Expressions are released when playback ends. Faces must be visible and
associated with the tracked body's nose. Run `npm run test:expressions`
from `frontend` to check playback and reset. Set
`INFLICTION_FACE_TEST_IMAGE` to a local portrait to include face detection.
### Authored motion sequences

Use `avatar.learn_motion` to save a described gesture as 2–60 keyframes.
Each frame has a duration in seconds and may include local bone angles,
finger curls and facial expressions. Omitted values hold their previous
values, starting at neutral. Set `repeat` to 1–8 to repeat the sequence
within a 60-second total. Optional root offsets are cumulative in avatar
height units and accumulate across repetitions. Use `avatar.play_motion`
with the saved name to play it. Facial results depend on the avatar rig.

### Bundling the GustavosCompanion runtime

The optional Windows package can include a published GC WPF application and
its Unity player. Publish the WPF app with its assets and place the complete
Unity build in its `UnityPlayer` subdirectory. The staging command checks for
`GustavosCompanion.exe`, `UnityPlayer/GustavosCompanion3D.exe` and
`UnityPlayer/GustavosCompanion3D_Data`.

From `frontend`, run `npm run stage:gc -- "C:\path\to\publish"`, then
`npm run dist:gc` or `npm run dist:dir:gc`. Infliction discovers the bundled
runtime automatically. A separately selected executable remains available
when no bundled runtime is present. Staging refuses to overwrite an existing
directory. Building GC itself requires .NET 10 and the Unity Editor with the
project's packages. A real GC publish and packaged launch have not been
verified in this environment.

### Companion memory

Studio and desktop prompts use a project-independent memory stored under the
Infliction vault directory as `data/companion-memory.enc`. The existing vault
encrypts the file. The agent can use `companion_control` with
`action=memory_save` and `arguments.text`, an optional stable `key` and
`pinned`. Use `memory_search` to list or find entries and `memory_delete`
with the key to remove one. Saving is requested explicitly in the companion
instructions. Relevant keyword matches and pinned entries are supplied to
companion sessions. The selected model receives recalled facts, including
when a remote provider is selected. Recall is lexical and may miss synonyms.
Memory context is stripped from stored system messages. Explicit tool results
can remain in the project's chat history.

### Desktop reminders

Companion prompts can create, list and delete reminders through
`companion_control` actions `reminder_add`, `reminder_list` and
`reminder_delete`. Add uses `text`, an ISO-8601 `due` timestamp with
timezone and optional `repeat_seconds`. Delete uses the reminder ID.
The agent receives the current local time for interpreting relative requests.
Reminders are encrypted in the vault and delivered as native desktop
notifications while Infliction is running. Overdue reminders are delivered
after the next launch. Repeating reminders skip missed intervals.
Delivery is retried after a lease expires if notification submission fails.
Operating-system notification settings may suppress display.

### Explicit screen requests

In chat or by voice, ask “Was siehst du auf meinem Bildschirm?” to capture
the display containing the cursor. Ask “Analysiere Monitor 2” or use
`/screen primary`, `/screen active` or `/screen all` for other displays.
Monitor numbers follow the desktop layout from left to right, then top to
bottom. Up to eight captures can be attached within the existing image
limits. The local vision model receives the captures with the prompt.
Capture errors leave the prompt available for retry. There is no background
screen polling. Electron monitor capture requires a live desktop session.

### Reference clothing colors

Attach a reference and ask “Übertrage die Kleidungsfarben aus diesem Bild”.
The local pose segmentation and face landmarks estimate dominant colors in
upper-body, lower-body and foot regions. Matching visible, named garment
materials are tinted and saved with the avatar preferences. Skin-like
samples and insufficient evidence are rejected. Colors are approximate.
Lighting, patterned fabrics and multiple layers can affect the result.
All upper garments share the upper-region estimate. This operation changes
material colors, it does not reconstruct garment geometry. Run
`npm run test:clothing` with `INFLICTION_CLOTHING_TEST_IMAGE` pointing to a
local full-body image for the Electron model smoke test.

### Procedural fitted garments

Ask the Companion to create a fitted shirt, long-sleeved top, shorts, trousers
or bodysuit in a color. The agent uses `avatar.tailor` with `style`,
`color` and optional `looseness` (0–1). Use `avatar.untailor` with the style
to remove it. Each style has one saved instance per avatar.

The generator extracts a shell from compatible skinned body surfaces,
retaining skin weights and morph targets. It offsets the shell from the body
and restores it from avatar preferences. Existing outfit meshes can be
hidden using `avatar.visibility` when needed. The cuts are fitted shells with
open edges. They do not include seams, collars or arbitrary garment topology. Fit and clipping depend on the source mesh.
Run `npm run test:tailor` for the Electron avatar and lifecycle check.

### Flared skirts and dresses

`avatar.tailor` also accepts `skirt` and `dress`. Set `length` from 0.35 to
1.75 in hip-to-knee distance units. The skirt is a continuous flared mesh
with procedural pleats and weights for the pelvis and legs. A dress combines
the skirt with the fitted short-sleeve upper surface. The geometry is saved
through the garment configuration and regenerated when the avatar loads.
A position-based simulation follows the skeleton and uses approximate leg collision capsules. It is enabled by default for generated skirts and dresses. Use `avatar.cloth` with `enabled` to toggle it per avatar. The simulation can still clip in extreme poses. Fitted upper garments remain skinned shells. Export uses the resting skinned geometry.
The Electron smoke test checks geometry, normalized weights, skeleton
response, cloth movement, pinned waist, reset and creation/removal for all available cuts.


### Reference skirt and dress silhouettes

Attach a frontal full-body image and ask “Übernimm den Rock aus diesem Bild”
or “Recreate the dress from this photo”. The local pose segmentation samples
the visible fabric across the hips and estimates the hem, width profile and
dominant color and a compact 32×32 visible fabric swatch. The swatch is wrapped around the skirt and repeated on its back. The resulting skirt is rigged and simulated. Dress tops use
the fitted shirt surface and the same sampled color. Multiple references
contribute to the median shape. The profile is saved with the garment.

The estimate requires visible hips and knees and a roughly frontal pose.
Patterned fabric, occlusion, backgrounds and perspective can affect the
result. It does not reconstruct hidden surfaces or sewing patterns. Fabric detail is limited to the sampled swatch.
Use a plain front view for best results.


### Desktop monitor selection

Ask the Companion to move to a numbered monitor. The agent can use
`avatar.desktop_layout` with `display` set to an index from
`capabilities.desktopDisplays`. Numbering follows the screen layout from
left to right, then top to bottom. The selected display is stored in the
Infliction user-data directory and used when opening desktop mode. If it
is disconnected, the overlay falls back to the primary display.


### Desktop response panel

The overlay's **Antwort** button opens the latest response. Responses appear
as they stream, with a stop button during generation. The panel closes after
15 seconds of inactivity unless pinned. Escape closes it. The panel remains
interactive while hovered or focused and displays plain text.
