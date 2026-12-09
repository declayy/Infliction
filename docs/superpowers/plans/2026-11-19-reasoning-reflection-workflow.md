# Reasoning and Reflection Workflow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Infliction's reasoning and reflection reliably guide multi-step work to evidence-backed completion while keeping simple chats responsive.

**Architecture:** Keep Qwythos Mythos as the primary tool agent. Add adaptive reasoning policy at the request/UI boundary and preserve it for repair turns. Replace the vague reflection verdict with a read-only, evidence-backed structured review and a bounded state transition for `DONE`, `ACTION`, and `BLOCKED`. Extend the QA runner to grade actual reasoning-enabled traces and resulting workspaces.

**Tech Stack:** Python 3.13, `unittest`, FastAPI NDJSON streaming, Ollama streaming/tool calls, Electron renderer JavaScript, Node `node:test`.

**Spec:** `docs/superpowers/specs/reasoning-reflection-workflow.md`

**Status reconciliation (2026-11-19):** The implementation already includes the automatic/on/off request policy, selective reasoning during repair, bounded evidence collection, structured reflection verdicts, and evidence-gated reviewer tests. Those code-level pieces are not equivalent to completing this plan: runner grading, paired live reasoning trials, packaged UI behavior, and real-model acceptance remain open. The checked boxes below intentionally remain open until the specific criteria are evidenced. Latest backend/frontend suites pass 444/444 and 24/24, but five-task live grading is still 0/5 and packaged UI smoke has reproduced a stale-build/read-only routing failure.

## Global Constraints

- Keep the default tool model `qwythos-v2-q4km:latest` (`backend/agent.py:56-58`); the former v1 model is retained only as `LEGACY_QWYTHOS_MODEL` for migration, and `qwythos-v2-mtp-q6k:latest` stays selectable.
- Do not introduce a Qwen or unapproved cloud model fallback.
- Keep reflection read-only; repairs use the normal bounded work loop.
- Keep the first coding action as a tool call in the same model response.
- Use `unittest.TestCase` and the project's `run_tests`/`python -m unittest discover -s backend/tests` flow.
- Never mark work complete without evidence after the last source change.

## Review Focus

- A chat setting displays reasoning as enabled while the API receives false: assert UI state, saved setting, and request payload agree.
- A failed test enters repair with reasoning disabled: assert the effective mode remains enabled when the user selected it.
- Context trimming drops the original requirement or latest failure: assert both survive in the final reflection/repair input.
- Reflection says `DONE` despite contradictory tests or missing files: assert evidence gate rejects it.
- Reflection repeatedly returns an actionable gap: assert the agent repairs within budget and reports the gap accurately without a pointless question.

---

### Task 1: Reasoning mode policy and truthful UI state

**Files:**
- Modify: `backend/server.py` (`ChatRequest` defaults and request mapping)
- Modify: `backend/agent.py` (`_run` phase/mode selection)
- Modify: `frontend/renderer/app.js` (default and persisted setting)
- Modify: `frontend/renderer/index.html` (initial brain control state/label)
- Test: `backend/tests/test_agent_reflection.py`
- Test: `frontend/tests/renderer.test.mjs`

**Interfaces:**
- The API accepts an optional `think` value. Omitted or `null` selects automatic mode. `false` and `true` retain their explicit meaning for existing clients. The renderer represents all three choices and the backend emits the effective mode per phase.
- Existing tool model and model-router selection stay unchanged.

- [ ] Add failing tests for the current mismatch: initial UI state and `/api/chat` default, omitted and `null` values, preservation of saved explicit on/off choices, complex coding default-on and simple conversation default-off.
- [ ] Add failing agent tests that capture `think` on the initial coding turn, after a failed test, and during bounded repair; verify explicit user-off remains off.
- [ ] Implement an explicit reasoning policy helper that takes task class plus user override and returns effective mode; do not overload `deep` to mean reasoning.
- [ ] Emit phase metadata or status text that accurately tells the UI whether hidden reasoning is enabled; keep hidden reasoning private.
- [ ] Run targeted Python and renderer tests.

### Task 2: Preserve reasoning selectively through repair and timeout recovery

**Files:**
- Modify: `backend/agent.py` (tool/recovery/reflection call options)
- Test: `backend/tests/test_agent_reflection.py`

**Interfaces:**
- Use the effective reasoning policy from Task 1 for each phase.
- Keep existing timeout/tool/token budgets bounded and trace model metrics.

- [ ] Add failing tests for failed-test repair, artifact repair, timeout recovery, and reflection-directed repair with reasoning selected.
- [ ] Implement per-phase reasoning: honor the user's choice on substantive diagnosis/repair; leave mechanical finalization and simple chat fast where appropriate.
- [ ] Ensure mode metadata and token/time limits remain visible in `model_metrics`.
- [ ] Run targeted tests and check that ordinary tool-selection calls still emit the first action without an extra planning-only call.

### Task 3: Evidence packet and structured reflection verdict

**Files:**
- Modify: `backend/agent.py` (`REFLECTION_PROMPT`, evidence builder, reflection state machine)
- Test: `backend/tests/test_agent_reflection.py`

**Interfaces:**
- Add a pure helper such as `_build_reflection_evidence(task, messages, workspace, changed_paths, validation_results) -> str`.
- Parse a strict verdict type: `DONE`, `ACTION: ...`, or `BLOCKED: ...`; reject malformed output as an open gap.
- Reflection model call remains `allow_tools=False` and may use thinking according to Task 1/2.

- [ ] Add failing tests asserting evidence includes original task, current changed source, ordered tool outcomes, latest test/build result, and validator result.
- [ ] Add failing tests proving context fitting preserves original task and latest failure under `num_ctx` pressure.
- [ ] Add failing tests rejecting `DONE` against failed/stale tests, missing requested artifacts, build failure, or absent verification evidence.
- [ ] Add failing tests that `ACTION` produces one specific repair pass without a user question, while a genuine `BLOCKED` yields exactly one focused question.
- [ ] Add failing tests that reflection tool calls are rejected/ignored and reflection chunks render as one trace item.
- [ ] Implement prioritized, bounded evidence collection; exclude secrets and binary files; cap source/output sizes.
- [ ] Implement strict verdict parsing and bounded transitions. After a repair, rerun affected checks and reflect on updated evidence.
- [ ] Run targeted tests, then the full backend suite.

### Task 4: Evidence-aware independent review

**Files:**
- Modify: `backend/agent.py` (reviewer prompt and evidence filtering)
- Modify: `backend/providers.py` only if the chosen local reviewer routing needs correction
- Test: `backend/tests/test_agent_reflection.py`
- Test: `backend/tests/test_providers.py`

**Interfaces:**
- Optional reviewer remains non-tool-calling and cannot directly complete or mutate the task.
- Reviewer receives the bounded evidence packet, not just a final-answer fragment.

- [ ] Add failing tests proving reviewer sees source/test/trace evidence and cannot override contradictory tool results.
- [ ] Run a small offline review-quality test with installed reviewer candidates; keep a reviewer disabled if it does not improve defect detection or adds excessive latency.
- [ ] Implement evidence-backed reviewer input and preserve current false-claim suppression.
- [ ] Run targeted backend tests.

### Task 5: Reasoning-on live evaluation and performance grading

**Files:**
- Modify: `backend/qa/run_diverse_live_eval.py`
- Modify: `docs/qa/2026-11-18-offline-workflow-simulation.md`
- Add if useful: `backend/qa/README.md` with repeatable run commands

**Interfaces:**
- Runner must record requested and effective `think`, first visible answer, first tool action, per-call time/tokens, tool outcomes, final gaps, tests/build, and a task-specific semantic grade.
- Evaluation tasks remain independent fresh workspaces.

- [ ] Add runner tests for exact mode and evidence capture.
- [ ] Grade EXE startup from a successful `tool_result` whose `name` is `verify_exe`. Keep build and verification results distinct. Cover a successful build without startup verification, a failed startup check, and a successful check with the existing German output.
- [ ] Run all five diverse tasks with reasoning enabled; do not silently count `think=False` runs as reasoning-quality evidence.
- [ ] Run a paired reasoning-off/on subset to compare success rate and latency without weakening acceptance criteria.
- [ ] For each task, independently inspect final files and test/build output. Require TicTacToe EXE build and `verify_exe`.
- [ ] Record every failure and rerun only after a concrete fix; avoid treating one successful trial as reliability proof.

### Task 6: Full verification and package refresh

**Files:**
- Modify/build: `backend/build_exe.py`, `frontend/package.json` only if the existing packaging path requires it
- Output: `frontend/release/infliction.exe` and the user's Desktop copy only after verified build

- [ ] Run `python -m unittest discover -s backend/tests` and `npm test` after the final source change.
- [ ] Run the bundled backend smoke test and confirm the packaged app carries the same backend build.
- [ ] Build the portable Electron app, verify its icon/resources, and compare output hashes before staging the Desktop copy.
- [ ] Start the packaged app and exercise chat, reasoning on/off, reflection, repair, and cancellation; verify no duplicate reflection messages or task resets.
- [ ] Report unresolved gaps honestly; do not mark the overall Infliction goal complete unless the full acceptance list is satisfied.
