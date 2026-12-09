# Infliction Architecture

<!-- architecture-source-fingerprint:c9d66751a3c46426a0ca04ede8e5653ec954dda753fb390ca3a5b94cc40c9c8c -->

Source-checked overview. Run `python backend/check_architecture_docs.py --check` to detect changes in the documented architecture modules; review the document and run `--update` to accept a new source fingerprint.

## Runtime components

| Component | Source | Responsibility |
| --- | --- | --- |
| Electron main process | `frontend/main.js`, `frontend/backend_shutdown.cjs` | Starts the packaged backend or the development server, waits for health, owns the child process, and coordinates shutdown. |
| Electron preload | `frontend/preload.js` | Exposes the narrow renderer bridge; renderer code does not receive unrestricted Node.js access. |
| Renderer | `frontend/renderer/` | Chat, editor, project explorer, settings, context menus, appearance, and UI actions. |
| HTTP application | `backend/server.py` | FastAPI routes, request models, authentication middleware, chat/event streaming, workspace operations, project state, model/provider and platform endpoints. |
| Agent runtime | `backend/agent.py`, `backend/active_task.py`, `backend/plan_mode.py`, `backend/checkpoints.py` | Conversational orchestration, planning, tool rounds, task continuity, run evidence, cancellation, and recovery. |
| Tool boundary | `backend/tools.py`, `backend/platform_*.py` | Tool schemas, dispatch, workspace-aware file operations, platform adapters, and structured results. |
| Provider adapters | `backend/providers.py`, `backend/ollama_client.py`, `backend/models.py` | Remote OpenAI-compatible providers, Ollama/local models, provider configuration, and model routing. |
| Project and secret state | `backend/projects.py`, `backend/crypto.py` | Project records, chat/history, research knowledge, checkpoints, and vault-backed secret handling. |
| Research and knowledge | `backend/tools.py`, `backend/defensive_research.py`, `backend/coding_knowledge.py`, `backend/knowledge_playbooks.py` | Web retrieval, source metadata, project knowledge, technical guidance, and playbooks. |
| Analysis integrations | `backend/reverse_toolkit.py`, `backend/binary_analysis.py`, `backend/mcp_client.py`, `backend/runtime_analysis.py` | Static file analysis, optional external analysis tools, REA MCP sessions, and separate runtime observations. |
| Browser and media adapters | `backend/browser_control.py`, `backend/platform_media.py` | CDP browser interaction and screenshots, local OCR, and tolerance-based screenshot comparison. |

## Main request flows

### Chat and tool execution

1. Electron launches the backend child and checks `GET /api/health`.
2. Renderer calls the HTTP API through the preload bridge.
3. `POST /api/chat` loads the project history and invokes the Agent.
4. Agent selects a model/provider, builds the request with registered tool schemas, and dispatches approved tool calls through `run_tool`.
5. The response and run events are streamed back to the renderer; durable project state is stored through `ProjectStore`.
6. Cancel/steer requests use separate API operations so they do not masquerade as new user messages.

### Workspace and editor

Renderer file operations go through `/api/tree`, `/api/dir`, `/api/file`, `/api/create`, `/api/delete`, `/api/rename`, and `/api/search`. The backend resolves paths through `Workspace`; editor operations therefore share the same workspace boundary as agent tools.

### Model selection

The HTTP model/provider endpoints expose configured remote providers and local Ollama/llama.cpp runtimes. `ModelRouter` and the provider clients own request translation and fallback behavior; Electron is a process/UI host, not the model execution layer.

### Analysis

Static file analysis is routed through `reverse_toolkit` and its format-aware workflow selection. REA MCP and local reverse-toolkit integrations are separate providers. `runtime_analyze` is a distinct process-observation interface and does not imply static-file decompilation.

## Interface groups

- **Desktop ↔ backend:** loopback HTTP API, health check, instance-authenticated shutdown, and NDJSON chat/event streams.
- **Renderer ↔ Electron:** preload-exposed IPC/API bridge.
- **Agent ↔ tools:** JSON tool-call schemas in `tools.py`, registry/dispatcher in `TOOL_FUNCS` and `run_tool`.
- **Agent ↔ model providers:** provider adapters and Ollama client.
- **Agent ↔ external analysis:** MCP client plus optional local CLI/library integrations.
- **Backend ↔ project data:** `ProjectStore`, workspace-scoped files, vault, task/run ledgers, and checkpoint state.

## HTTP route families

Routes are declared directly on the FastAPI application in `backend/server.py`. The observed groups are health/platform state; workspace/files/drives; projects/messages/run history/knowledge; models/providers/vault; chat/cancel/steer/commands; plans/agents/checkpoints/memory; browser/self-review; REA/lab/MCP; and search/defensive-research endpoints. Exact paths are exposed by FastAPI's OpenAPI schema at runtime.

## Architecture decisions visible in code

- Electron owns backend startup and shutdown so the desktop app can reap its child process.
- The renderer communicates through a preload bridge and the backend HTTP API rather than importing Python implementation modules.
- Agent capabilities are declared in JSON schemas and routed through one registry; adapters return structured success/error data.
- Provider adapters separate model-specific request handling from Agent orchestration.
- Static binary analysis, active-process observation, and REA MCP are separate interfaces with separate evidence.
- Long-running task state and chat history live outside the current model prompt so context fitting does not define persistence.

## Known documentation gaps

- The source fingerprint detects changes but does not regenerate this file. There is no automated import/dependency graph.
- No architecture decision record (ADR) index exists; the decisions above are observations from code, not a complete history of why they were chosen.
- External service protocols and the full persistence/encryption schema are documented in their source modules and tests, not reproduced here.
