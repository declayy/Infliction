# Reasoning and Reflection Workflow

## Purpose

Make Infliction reason deliberately on complex work, use reflection to find real unfinished or incorrect work, repair actionable findings, and ask the user only when a real decision blocks progress. Keep normal chat fast. Preserve the Qwythos Mythos local model as the tool-capable default and retain the uncensored model policy.

## Findings and current status

1. **Reasoning is adaptive by default.** `frontend/renderer/app.js:28-29` initializes `think` to `null` and `thinkDepth` to `"normal"`; `backend/server.py:210-211` defaults `ChatRequest.think` to `None` and `thinking_depth` to `"normal"`. With `normal`, substantive file/fix/analysis tasks reason in every round; only greetings and simple factual questions stay fast. An explicit user `think=False` always wins. (Urspruenglich war `think=false` der Standard; das ist behoben.)
2. **The work loop's `deep` flag is not the model's reasoning flag.** The old `think=self.think and deep` form no longer exists. `agent.py:10147` computes `reasoning_enabled = _effective_reasoning(task, self.think)`, and `:10684-10693` applies `_phase_reasoning_enabled(..., thinking_depth=self.thinking_depth)`; `extended` keeps `deep` across all rounds (`:10660-10661`). Recovery and repair no longer silently switch reasoning off.
3. **Reflection uses a deliberately compact, text-only verdict.** The final reflection call uses `think=False`, `temperature=0.3`, and `num_predict=200` (`agent.py:12842-12844`). Der veraltete Wert `num_predict=1000` kommt im Code nicht mehr vor.
4. **Reflection has an explicit evidence contract.** `REFLECTION_PROMPT` (`agent.py:553-571`) requires `DONE`, `ACTION:`, or `BLOCKED` (not `GAP`), contains a five-point checklist and a `<belege>{evidence}</belege>` block fed by `_reflection_evidence()`. Requirements are paired with current files, test/build results, and tool outcomes instead of relying on the implicit transcript only.
5. **Actionable and blocked findings are conflated.** Any non-`DONE` reflection gets one repair pass. If a later gap remains, the final response asks what missing information to use even when the model identified a repairable implementation task.
6. **The optional second reviewer sees too little evidence.** The reviewer receives only the user task and a fragment of the final answer, not the changed source, test output, or tool trace. It cannot independently review the implementation.
7. **Live evaluation exercises adaptive reasoning by default.** `backend/qa/run_diverse_live_eval.py:728-730` uses `store_true`/`store_false` with `parser.set_defaults(think=None)` and passes `think=think` at `:567`. With `None`, `agent.py:3213-3255` activates reasoning for file/fix/analysis tasks under `thinking_depth="normal"`; only internal hard overrides use `think=False`. Existing passing unit tests still do not prove that a live model catches and repairs multi-step mistakes.
8. **The latest complete TicTacToe live run failed.** It took 426.33 seconds, created the GUI and tests, but left failing tests, no EXE, and no verified build. A later run has no `results.json`, so it provides no valid pass evidence. (Historischer Stand, kein aktueller Lauf.)

## Required behavior

### Reasoning policy

- Use adaptive reasoning: complex coding, refactoring, research, and multi-requirement tasks default to reasoning enabled; greetings and simple factual questions remain fast and reasoning-off. Respect an explicit user setting for the current task.
- Make the effective mode visible and truthful in the UI. A phase called “Reasoning” must not imply hidden model reasoning when `think` is false.
- Keep the first action rule: for concrete coding tasks, reason internally before selecting the first tool, then call the tool in that same model response. Do not add a separate planning-only round that delays the first action.
- Preserve reasoning where it has the highest value: initial task decomposition, interpretation of failed tests/builds, and reflection-directed repair. Use bounded token and time budgets; record mode, first visible latency, duration, token counts, and outcome.
- Context trimming must preserve the exact original task and the latest failed-test/build evidence in repair and reflection calls.

### Reflection contract

- Reflection stays read-only and cannot invoke tools.
- Give reflection an explicit evidence packet: original user task; changed/current relevant files; chronological tool outcomes; latest test and build/EXE verification output; deterministic validator results; and any user-approved constraints. Cap and prioritize this packet so the original requirements and latest failure survive context fitting.
- Require a structured verdict with exactly three semantic outcomes:
  - `DONE`: every requested deliverable and behavior has concrete evidence; required tests/build/runtime checks passed after the last source change.
  - `ACTION`: name a specific unmet requirement, cite the contradictory/missing evidence, and state the next minimal repair. Infliction continues without asking the user.
  - `BLOCKED`: name the exact user decision or missing external input that prevents progress and ask one focused question. Do not use this for work the agent can perform.
- Reject `DONE` when tool/test evidence contradicts it, the evidence packet is incomplete, a file changed after its last passing test, or an explicit artifact is missing.
- After `ACTION`, perform a bounded repair with the relevant tools, rerun affected tests/checks, then reflect against the updated evidence. Stop only at a clear attempt budget; report remaining actionable gaps without pretending that user input is needed.
- Keep reflection output to one final verdict in the trace; never render streamed fragments as multiple separate reflection steps.

### Completion and user-visible reporting

- Distinguish “the model says it is done” from “the workflow verified it.”
- Final success requires every explicit deliverable, behavior, and requested check to have evidence. Otherwise report partial progress and the exact remaining action or true blocker.
- Report useful timings (first visible answer, first tool, total duration) and whether model reasoning was enabled, without exposing hidden chain-of-thought as user-facing content.

## Constraints

- Default coding model is `qwythos-v2-q4km:latest` (`backend/agent.py:56-58`); the former v1 model is retained only as `LEGACY_QWYTHOS_MODEL` for migration. `qwythos-v2-mtp-q6k:latest` remains selectable.
- Do not switch to Qwen or silently add a censored/cloud model.
- Installed Dolphin models are not tool-capable according to current local capability checks; they may only be considered as optional text reviewers after a real review-quality test.
- Do not claim “Luna” is installed or connected. The current Ollama model list contains Qwythos, Dolphin, Qwen, MiniCPM, and an embedding model, but no model named Luna.

## Acceptance criteria

1. Unit tests prove the effective reasoning flag for simple chat, new coding tasks, repair after failed tests, timeout recovery, and reflection.
2. UI and API defaults agree; persisted user choice is respected and the displayed state matches the request sent to the backend.
3. Reflection receives current source and tool/test/build evidence, not only a final-answer summary.
4. Reflection cannot return `DONE` for missing artifacts, failing tests, stale tests, failed EXE smoke tests, or unverified user requirements.
5. An actionable reflection finding causes an actual bounded tool action, not a clarification question; a genuine blocked finding asks one clear question and does not replay the task.
6. Reflection tool calls are ignored/rejected, repeated reflection output is emitted once, and repair/reflection loops terminate at a documented bound.
7. Tests cover evidence trimming and verify that original requirements plus the latest failure survive the model context budget.
8. Real-model evaluation uses reasoning-enabled mode for complex tasks and records the effective mode. At least five different tasks are run; each task is graded from both full trace and final workspace state. TicTacToe must pass unit tests, build an EXE, and pass `verify_exe` before that workflow is marked successful.
9. Full backend and frontend suites pass after the final change; the packaged backend smoke test and rebuilt desktop app are verified after source changes.
