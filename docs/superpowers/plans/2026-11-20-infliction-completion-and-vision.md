# Local Vision Integration Plan

## Goal
Integrate private local image input into Infliction chat using the verified Qwythos v2 MTP Q6 Ollama model and BF16 projector. User also requires a held-out complex project test with research and iterative guidance before completion.

## Constraints
- No remote image fallback. Image messages are accepted for both local Qwythos v2 models (`qwythos-v2-q4km:latest` and `qwythos-v2-mtp-q6k:latest`, `backend/agent.py:69`); both are listed in `IMAGE_CAPABLE_LOCAL_MODELS`.
- One PNG/JPEG/WebP image per message, at most 8 MiB decoded; encrypted project persistence uses existing vault storage.
- Preserve text-only request behavior and provider routing.
- No comments added unless necessary.

## Tasks
1. Add validation helper and backend tests (magic bytes, MIME match, base64 strictness, size ceiling).
2. Add ChatRequest image support; validate/decode/resize image data, attach images to user messages, preserve encrypted history, cap retained vision context, and force local model routing whenever prior/current images are present. Reject remote routing and test privacy boundaries.
3. Add composer attach/preview/remove and image serialization/history display; renderer tests.
4. Add a bounded, read-only binary triage tool inspired by Ghidra/Rizin workflows and a sourced local Windows/RAM/log/cache/file-format/RE reference database; make researched sources encrypted and searchable across projects.
5. Run synthetic image through actual Infliction chat endpoint against installed Ollama Q6 MTP plus projector; verify encrypted persistence and no remote request.
6. Run full backend and frontend suites, fix regressions, update plan/results.
7. Run a held-out, complex research-and-build project using the actual app/chat workflow. Grade correctness, research sourcing, context retention, requested refinements, complete artifact/build, latency, and stop/resume behavior without modifying the test workspace to help the model.
8. Rebuild and smoke-launch packaged Infliction, verify icon/runtime dependencies and desktop executable if feasible; report remaining gaps honestly.

## Completion gate
Do not call Infliction complete unless the vision path works locally and the held-out complex project is built successfully through chat with research and user-guided refinements. A green unit suite alone is insufficient.

## Latest QA result — 2026-11-20
- Backend suite: 664 passed.
- Frontend suite: 28 passed.
- Packaged `release/infliction.exe` rebuilt with the updated backend and `ffmpeg.dll` included.
- Held-out chat gate: failed on the first run. The model built an unrelated CSV age parser, claimed fabricated research and test results, and missed the requested Windows triage application. The workspace contains only the AI-generated unrelated parser and test; it was not manually modified.
- Root cause found in `agent.py`: mentioning CSV as an import/export format activated the CSV-analysis task prompt and CSV-specific repair flow. Added `_is_csv_primary_task` so CSV guidance applies only when CSV parsing/analysis is the primary request, plus a held-out regression test.
- Retest of the built app is pending: Windows Security displayed a firewall prompt for `infliction-backend` offering public and private access. No broad network permission was granted. Await the user's selection before controlling that prompt and rerunning the chat gate.


## Follow-up verification — 2026-11-20
- Fixed broad website-task routing: vendor-site research no longer activates website-builder prompts, validators, or repair paths; real website build/fix tasks remain recognized, including `tests/test_site.py` paths.
- Added regression cases for incidental website research, portfolio/e-commerce sites, and website test-repair routing.
- Backend suite: 665 passed. Frontend suite: 28 passed. Python compile check passed.
- Rebuilt portable `frontend/release/infliction.exe` (221,471,210 bytes); packaged backend and Electron `ffmpeg.dll` are present. App launched and rendered its UI.
- Copied the rebuilt executable to `C:\Users\Gstv\Desktop\infliction.exe`.
- The previous held-out project still contains the earlier failure. A fresh in-app retest is still required. A Windows Firewall permission surface (PickerHost) is blocking UI input; the requested choice remains unanswered. Do not mark completion until the fresh chat builds and verifies the complex researched project with a guided refinement.

## Harness regression found in packaged chat — 2026-11-20
- Started the packaged Desktop app and drove its local chat API with Qwythos MTP Q6. First content arrived in 8.1 seconds; the app used live web search/fetch tools.
- Held-out SentinelDesk task failed after 20 action rounds and about 124 seconds. Qwythos repeated PE/Event Log searches, tried three invalid Microsoft URLs, then created only `main.py`; that file contained a malformed PE parser. It did not create the requested test, README, or requirements file. The run correctly reported missing files, but the tool budget had already been spent.
- Fixed parser extraction for Microsoft Learn pages with `show-table-of-contents` on the root HTML element; direct fetch now returns readable PE, Sysmon, and event documentation.
- Added a bounded research phase: exact repeated web searches are rejected, web search/fetch budgets scale with the requested source count, and explicit counts require distinct successfully fetched URLs from the required primary domain. The agent prompt reserves at least eight action rounds for implementation/tests.
- Relevant Windows/RAM/log/cache/PE/RE references are now loaded before the first model response for matching tasks. Trigger matching is token-aware so ordinary small talk and generic Windows app tasks do not receive the extra knowledge context. Added curated Get-WinEvent/wevtutil filter/export guidance with Microsoft sources.
- Verified that fetched research is encrypted in global `knowledge.enc` and is searchable from another project; existing regression test covers this.
- Backend suite: 679 passed. Frontend suite: 28 passed. `compileall` passed.
- Remaining gate: rebuild Desktop executable from these latest changes, run a fresh blank-workspace complex app task in chat, provide staged user-style refinement, and independently check files/tests/source citations. Also exercise a real image through the local Q6 vision API and verify persisted image data remains encrypted. The prior failed workspace stays untouched.

## Live continuation and completion-gate findings — 2026-11-20
- Live app first continuation did not recognize the original task because the automated Windows console submission replaced `ü` in `ursprünglichen` with `�`; ASCII `urspruenglichen` correctly triggered the existing original-task resolver. The model then created only `pyproject.toml` and reported the task open.
- Added pending-state recognition for explicit incomplete completion text, and a generic requested-package artifact check for named README, `python -m` CLI entrypoint, requested test files, `pyproject.toml`, and requested sample evidence. These checks are fed into the existing bounded repair path.
- A later live continuation created a CLI stub and README, attempted tests, then stopped at the tool limit with `ModuleNotFoundError: No module named 'sentineldesk.core'`. It has not implemented the package or passed tests; this remains a failure, not a completion.
- Live research also showed the model inventing Microsoft URLs and receiving 404s. Added a source gate that rejects fetch URLs absent from task search results (while allowing user-provided URLs and direct fetches when no search result exists), and exact unread search-result URLs are now added to internal research recovery guidance.
- Inspection of the encrypted live transcript found a deeper context bug: several newly introduced `INTERNAL ...:` recovery messages were missing from `_INTERNAL`, so they were persisted and could be selected as the "original task" on continuation. `_is_internal` now recognizes the standardized uppercase internal marker generically, and regression coverage confirms those messages are stripped and cannot replace the actual task.
- Earlier test requests also contained a replacement character where Windows-console UTF-8 handling corrupted `ü`; the resolver could then mistake a continuation for the original task. Continuation detection now recognizes the sentence structure even with a damaged adjective, and a regression test confirms the original SentinelDesk brief is recovered from the real stored transcript.
- The next packaged chat turn preserved the original SentinelDesk task, but repeated the failing `run_tests` call several times without modifying the broken import. Added a general guard requiring a successful file repair after a failed test run before tests can be repeated; covered with a regression test.
- Backend suite: 693 passed; `compileall` passed. Frontend suite: 28 passed.
- Required next steps: package these latest changes, continue fixing the AI-generated held-out project only through the chat, get all tests and end-to-end evidence to pass, and do a staged user-guided refinement. Do not mark complete until the actual packaged app finishes that process.
