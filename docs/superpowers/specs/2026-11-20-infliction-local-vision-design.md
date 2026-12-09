# Infliction local image input

## Intent

Let users attach images to a chat and have the local Qwythos model analyze them. This extends Infliction's coding workflow to screenshots, diagrams, and visual project references without sending images to an external provider.

## Goals

- Attach, preview, and remove supported image files in the chat composer.
- Pass image bytes only to a verified local vision-capable runtime.
- Use a local Qwythos v2 model from `IMAGE_CAPABLE_LOCAL_MODELS` (`backend/agent.py:69`): `qwythos-v2-q4km:latest` or `qwythos-v2-mtp-q6k:latest` with its matching BF16 vision projector.
- Preserve follow-up context for image messages while keeping stored image data private and bounded.
- Report a clear error if the local vision model/runtime is unavailable; never silently send images to a remote API.

## Non-goals

- OCR/document ingestion pipelines, video, or live camera capture.
- Cloud vision fallback.
- Claiming image understanding quality without a local visual regression set.

## Approaches

1. **Import the Q6 model and projector into Ollama.** This keeps Infliction's existing local runtime and API path. Use it only if this installed Ollama version exposes vision capability and passes image requests end to end.
2. **Use a local llama.cpp server as the vision runtime.** It accepts the Q6 GGUF and `mmproj` explicitly and offers an OpenAI-compatible local API. Add a managed, loopback-only sidecar if Ollama cannot pass the import and vision checks. This is the selected fallback because it keeps inference local and makes the projector relationship explicit.
3. **Use a hosted vision API.** Rejected because images would leave the PC and provider behavior would vary.

The selected behavior is Ollama-first validation with automatic use of the local llama.cpp sidecar only when Ollama fails the real projector/image checks. No remote image fallback is allowed.

## Constraints and decisions

- Current Infliction chat requests contain text only; image input requires renderer, API, model client, and persistence changes.
- The current imported Q4 model reports text, tools, and thinking capabilities only. Q6 MTP vision is not considered ready until the projector is connected and verified.
- Validate image count, encoded size, and MIME type before inference. Accept PNG, JPEG, and WebP; reject SVG and arbitrary files.
- Keep attachment bytes out of system instructions and tool output. Store them with the project's existing encrypted data path or an encrypted project attachment store, then restore them only for the image-bearing user turns.
- Bound images per turn and image size so image context cannot silently exhaust the configured context window.
- The runtime listens on loopback only and does not download models implicitly during chat.

## Verification

- Unit tests cover invalid MIME, malformed base64, oversize/count limits, encrypted persistence, image-history restoration, and the no-remote-fallback invariant.
- Renderer tests cover attach/preview/remove and request serialization.
- Runtime checks confirm `qwythos-v2-mtp-q6k` has image capability, and a local synthetic image is correctly identified through Infliction's actual chat endpoint.
- Existing text-only workflows remain green.

## Builder choices

- Keep the model/projector files under `E:\Models\Qwythos-9B-v2`; Ollama or llama.cpp stores/loads the runtime copy as required.
- Default to 1 image per message and 8 MiB per image unless the runtime proves a lower safe limit.
- Do not write image payloads into the workspace or expose them as agent filesystem tools.
