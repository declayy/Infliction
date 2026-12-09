"""Stufe 5: Echter Agentenlauf ueber alle Paritätswerkzeuge in einer Kette.

Der Modell-Client ist deterministisch ersetzt; Agent, Tools, Hooks,
Checkpoints, Memory und SSE-Events laufen echt.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent
from checkpoints import sha256_text, store_for
from commands import resolve_slash_invocation
from tools import Workspace, run_tool


class ParityModel:
    """Liefert eine feste Folge von Tool-Aufrufen, dann das finalewort."""

    def __init__(self, sequence: list[list[dict]], reviewer_response: str | None = None):
        self.sequence = sequence
        self.reviewer_response = reviewer_response
        self.calls: list[dict] = []
        self.primary_calls = 0

    async def stream_chat(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("model") == "reviewer" and self.reviewer_response is not None:
            yield {"kind": "content", "text": self.reviewer_response}
            yield {"kind": "done", "message": {}, "tool_calls": []}
            return
        index = self.primary_calls
        self.primary_calls += 1
        if index < len(self.sequence):
            for item in self.sequence[index]:
                yield item
            return
        yield {"kind": "content", "text": "Alle Schritte ausgefuehrt."}
        yield {"kind": "done", "message": {}, "tool_calls": []}


class EvidenceReviewModel:
    def __init__(self, verdict: str):
        self.verdict = verdict
        self.calls: list[dict] = []

    async def stream_chat(self, **kwargs):
        self.calls.append(kwargs)
        yield {"kind": "content", "text": self.verdict}
        yield {"kind": "done", "message": {}, "tool_calls": []}


class Level5AgentParityWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_custom_mcp_tool_is_discovered_validated_and_dispatched_by_agent(self):
        class CustomToolSession:
            def __init__(self):
                self.calls = []

            def list_tools(self):
                return [{
                    "name": "echo",
                    "description": "Return the supplied text for a local custom workflow.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                        "additionalProperties": False,
                    },
                }]

            def call(self, name, arguments):
                self.calls.append((name, arguments))
                return f"custom result: {arguments['value']}"

        class CustomToolModel:
            def __init__(self):
                self.calls = []

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    schemas = kwargs.get("tools") or []
                    self.discovered = [
                        item["function"]["name"] for item in schemas
                        if item.get("function", {}).get("name") == "mcp__custom__echo"
                    ]
                    yield {"kind": "tool", "id": "custom-invalid",
                           "name": "mcp__custom__echo",
                           "arguments": {"unexpected": "bad"}}
                    return
                if len(self.calls) == 2:
                    yield {"kind": "tool", "id": "custom-valid",
                           "name": "mcp__custom__echo",
                           "arguments": {"value": "hello"}}
                    return
                yield {"kind": "content", "text": "Custom tool completed."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_path = root / ".infliction" / "mcp.json"
            config_path.parent.mkdir(parents=True)
            config_path.write_text(json.dumps({"servers": {
                "custom": {
                    "transport": "http", "url": "http://custom.invalid/mcp",
                    "approval": "auto",
                },
            }}), encoding="utf-8")
            session = CustomToolSession()
            from mcp_client import MCPManager
            manager = MCPManager()
            model = CustomToolModel()
            agent = Agent(model, Workspace(temp), "test", reflections=False)
            with patch("mcp_client.MCP_MANAGER", manager), \
                    patch.object(manager, "_session", return_value=session):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": "Use the custom echo tool on hello."}],
                    "Use the custom echo tool on hello.", persist=False,
                )]

        self.assertEqual(model.discovered, ["mcp__custom__echo"])
        self.assertEqual(session.calls, [("echo", {"value": "hello"})])
        results = [event for event in events if event.get("type") == "tool_result"]
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["ok"], results[0])
        self.assertIn("custom result: hello", results[0]["preview"])
        rejected = [event for event in events if event.get("type") == "note"]
        self.assertTrue(any("passen nicht zum Schema" in event.get("text", "")
                            for event in rejected), events)
        self.assertEqual(len(model.calls), 3)

    async def test_duplicate_json_error_keeps_targeted_recovery_through_agent_loop(self):
        class DuplicateJsonModel:
            def __init__(self):
                self.calls = []
                self.received_targeted_recovery = False

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                call_number = len(self.calls)
                if call_number in (1, 2):
                    yield {"kind": "tool", "id": f"bad-{call_number}",
                           "name": "read_json", "arguments": {
                               "path": "decompile.json", "array_path": "$",
                           }}
                    return
                if call_number == 3:
                    self.received_targeted_recovery = any(
                        "array_path='$'" in str(message.get("content") or "")
                        and "array_path" in str(message.get("content") or "")
                        and "Wiederhole nicht dieselben fehlerhaften Argumente" in str(
                            message.get("content") or ""
                        )
                        for message in kwargs.get("messages", [])
                        if message.get("role") == "user"
                    )
                    yield {"kind": "tool", "id": "corrected", "name": "read_json",
                           "arguments": {
                               "path": "decompile.json", "array_path": "functions",
                           }}
                    return
                yield {"kind": "content", "text": "Die Datei enthält FUN_1."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "decompile.json").write_text(json.dumps({
                "functions": [{"name": "FUN_1", "body": "return 1"}],
                "strings": ["entry"],
            }), encoding="utf-8")
            model = DuplicateJsonModel()
            agent = Agent(
                model, Workspace(temp), "test", reflections=False,
            )
            events = [event async for event in agent.run([{
                "role": "user",
                "content": "Lies decompile.json und analysiere die Funktionen.",
            }], "Lies decompile.json und analysiere die Funktionen.", persist=False)]

        tool_starts = [event for event in events if event.get("type") == "tool_start"]
        self.assertEqual([event.get("name") for event in tool_starts[-2:]], [
            "read_json", "read_json",
        ])
        self.assertTrue(model.received_targeted_recovery, model.calls[2]["messages"][-1])
        self.assertTrue(any(event.get("type") == "final" for event in events), events)

    async def test_agent_uses_exact_local_tokenizer_for_image_messages(self):
        class CountingModel(ParityModel):
            def __init__(self):
                super().__init__([])
                self.counted_images = False
                self.count_inputs = []

            async def count_input_tokens(self, _model, messages, _tools):
                self.count_inputs.append(messages)
                self.counted_images = any(message.get("images") for message in messages)
                return 200

        model = CountingModel()
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                model, Workspace(temp), "llama.cpp::vision-model",
                reflections=False, num_ctx=1024,
            )
            events = [event async for event in agent.run([{
                "role": "user", "content": "Beschreibe das Bild.",
                "images": ["iVBORw0KGgo="],
            }], "Beschreibe das angehängte Bild.", persist=False)]

        self.assertTrue(model.counted_images, repr(model.count_inputs))
        self.assertTrue(any(event.get("type") == "done" for event in events))

    async def test_independent_reviewer_rejects_incomplete_goal_requirements(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            reviewer = EvidenceReviewModel(
                '{"verdict":"fail","missing_requirements":["Add a mobile layout test"],'
                '"unsupported_requirements":[], '
                '"reason":"The source request requires a mobile layout test, which is absent."}'
            )
            agent = Agent(
                reviewer, workspace, "primary", reflections=False,
                reviewer_model="reviewer",
            )
            events = [event async for event in agent._exec_tools([], [{
                "id": "goal", "name": "task_tool", "arguments": {
                    "action": "add", "title": "[GOAL] Build Nightfall page",
                    "source_request": "Create a Nightfall page and add a mobile layout test.",
                    "requirements": '["Create a Nightfall page"]',
                    "assumptions": "[]", "open_questions": "[]",
                    "acceptance_criteria": (
                        '[{"text":"The page displays Nightfall",'
                        '"verification":{"tool":"read_file","contains":"Nightfall"}}]'
                    ),
                },
            }])]
            ok, detail = run_tool(workspace, "task_tool", {"action": "list"})

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertFalse(result["ok"])
        self.assertIn("mobile layout test", result["preview"])
        self.assertTrue(ok)
        self.assertNotIn("Build Nightfall page", detail)
        self.assertEqual(reviewer.calls[0]["model"], "reviewer")

    async def test_goal_intake_fails_closed_without_a_separate_reviewer(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            agent = Agent(ParityModel([]), workspace, "primary", reflections=False)
            events = [event async for event in agent._exec_tools([], [{
                "id": "goal", "name": "task_tool", "arguments": {
                    "action": "add", "title": "[GOAL] Goal without reviewer",
                    "source_request": "Create a local tool.",
                    "requirements": '["Create a local tool"]',
                    "assumptions": "[]", "open_questions": "[]",
                    "acceptance_criteria": (
                        '[{"text":"Tool starts","verification":'
                        '{"tool":"run_project_check","contains":"passed"}}]'
                    ),
                },
            }])]
            _, detail = run_tool(workspace, "task_tool", {"action": "list"})

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertFalse(result["ok"])
        self.assertIn("separates Reviewer-Modell fehlt", result["preview"])
        self.assertNotIn("Goal without reviewer", detail)

    async def test_independent_reviewer_rejects_marker_that_does_not_prove_criterion(self):
        class EvidenceStore:
            def get_run_events(self, project_id, run_id):
                self.request = (project_id, run_id)
                return [{
                    "event": "tool_finished", "run_id": run_id,
                    "step_id": "run-1:tool-1", "task_id": "T0001",
                    "tool_name": "run_tests", "ok": True,
                    "output_preview": "12 passed",
                }]

        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            self.assertTrue(run_tool(workspace, "task_tool", {
                "action": "add", "title": "[GOAL] Render the requested heading",
                "source_request": "Create a page that displays the heading Nightfall.",
                "requirements": '["The page displays Nightfall"]',
                "assumptions": "[]", "open_questions": "[]",
                "acceptance_criteria": (
                    '[{"text":"The page displays Nightfall",'
                    '"verification":{"tool":"run_tests","contains":"12 passed"}}]'
                ),
            })[0])
            reviewer = EvidenceReviewModel(
                '{"verdict":"fail","reason":"The output only reports a test count; it does not show Nightfall."}'
            )
            store = EvidenceStore()
            agent = Agent(
                reviewer, workspace, "primary", reflections=False,
                project_store=store, project_id="project-1", reviewer_model="reviewer",
            )
            agent._tool_context.run_id = "run-1"
            agent._tool_context.task_id = "T0001"
            events = [event async for event in agent._exec_tools([], [{
                "id": "verify", "name": "task_tool", "arguments": {
                    "action": "verify", "task_id": "T0001",
                    "criterion_id": "C0001", "evidence": "12 passed",
                },
            }])]
            _, detail = run_tool(workspace, "task_tool", {
                "action": "get", "task_id": "T0001",
            })

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertFalse(result["ok"])
        self.assertIn("does not show Nightfall", result["preview"])
        self.assertIn("[pending]", detail)
        self.assertEqual(reviewer.calls[0]["model"], "reviewer")
        self.assertEqual(store.request, ("project-1", "run-1"))

    async def test_independent_reviewer_allows_direct_evidence_and_verifies_task(self):
        class EvidenceStore:
            def __init__(self):
                self.events = [{
                    "event": "tool_finished", "run_id": "run-1",
                    "step_id": "run-1:tool-1", "task_id": "T0001",
                    "tool_name": "read_file", "ok": True,
                    "output_preview": "<h1>Nightfall</h1>",
                }]

            def get_run_events(self, project_id, run_id):
                return list(self.events)

        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            self.assertTrue(run_tool(workspace, "task_tool", {
                "action": "add", "title": "[GOAL] Render Nightfall",
                "source_request": "Create a page that displays Nightfall.",
                "requirements": '["The page displays Nightfall"]',
                "assumptions": "[]", "open_questions": "[]",
                "acceptance_criteria": (
                    '[{"text":"The page displays Nightfall",'
                    '"verification":{"tool":"read_file","contains":"<h1>Nightfall</h1>"}}]'
                ),
            })[0])
            reviewer = EvidenceReviewModel(
                '{"verdict":"pass","reason":"The saved file contains the requested heading."}'
            )
            store = EvidenceStore()
            agent = Agent(
                reviewer, workspace, "primary", reflections=False,
                project_store=store, project_id="project-1", reviewer_model="reviewer",
            )
            agent._tool_context.run_id = "run-1"
            agent._tool_context.task_id = "T0001"
            events = [event async for event in agent._exec_tools([], [{
                "id": "verify", "name": "task_tool", "arguments": {
                    "action": "verify", "task_id": "T0001",
                    "criterion_id": "C0001", "evidence": "<h1>Nightfall</h1>",
                },
            }])]
            _, detail = run_tool(workspace, "task_tool", {
                "action": "get", "task_id": "T0001",
            })

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"], result.get("preview"))
        self.assertIn("[verified]", detail)
        self.assertEqual(reviewer.calls[0]["model"], "reviewer")

    async def test_goal_agent_can_decompose_parent_into_persistent_verified_tasks(self):
        request = "/goal Build a small website with a landing page and tests"
        invocation = resolve_slash_invocation(None, request)
        model = ParityModel([
            [{"kind": "tool", "id": "goal", "name": "task_tool",
              "arguments": {
                  "action": "add", "title": "[GOAL] Small website",
                  "source_request": "Build a small website with a landing page and tests",
                  "requirements": '["Landing page exists", "Tests pass"]',
                  "assumptions": "[]", "open_questions": "[]",
                  "acceptance_criteria": (
                      '[{"text":"Page renders","verification":{"tool":"browser_control","contains":"Page renders"}},'
                      '{"text":"Test suite passes","verification":{"tool":"run_tests","contains":"passed"}}]'
                  ),
              }}],
            [{"kind": "tool", "id": "split", "name": "task_tool",
              "arguments": {
                  "action": "decompose", "task_id": "T0001",
                  "subtasks": (
                      '[{"title":"Build landing page","requirements":["Page exists"],'
                      '"acceptance_criteria":[{"text":"Page renders","verification":{"tool":"browser_control","contains":"Page renders"}}]},'
                      '{"title":"Run tests","requirements":["Tests run"],'
                      '"acceptance_criteria":[{"text":"Test suite passes","verification":{"tool":"run_tests","contains":"passed"}}],"depends_on":[1]}]'
                  ),
              }}],
        ], reviewer_response=(
            '{"verdict":"pass","missing_requirements":[],"unsupported_requirements":[],'
            '"reason":"All requested deliverables and constraints are represented."}'
        ))
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                model, Workspace(temp), "test", reflections=False,
                reviewer_model="reviewer",
            )
            events = [event async for event in agent.run(
                [{"role": "user", "content": request}],
                invocation["task"], persist=False,
            )]
            ok, detail = run_tool(
                agent.ws, "task_tool", {"action": "get", "task_id": "T0001"},
            )

        self.assertTrue(ok, f"{detail}\nEvents: {events}\nModel calls: {len(model.calls)}")
        self.assertIn("T0002 [todo]: Build landing page", detail,
                      f"Events: {events}\nModel calls: {len(model.calls)}")
        self.assertIn("T0003 [todo]: Run tests", detail)
        tools_used = [event.get("name") for event in events if event.get("type") == "tool_start"]
        self.assertEqual(tools_used[:2], ["task_tool", "task_tool"])
        self.assertTrue(any(event.get("type") == "done" for event in events))

    async def test_run_ledger_events_include_bound_task_id(self):
        class EventStore:
            def __init__(self):
                self.event = None

            def append_run_event(self, project_id, event):
                self.project_id = project_id
                self.event = event
                return True

        store = EventStore()
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                ParityModel([]), Workspace(temp), "test", reflections=False,
                project_store=store, project_id="project-1",
            )
            agent._active_run_id = "run-1"
            agent._tool_context.task_id = "T0007"

            saved = await agent._record_run_event(
                "tool_finished", step_id="run-1:tool-1", ok=True,
            )

        self.assertTrue(saved)
        self.assertEqual(store.project_id, "project-1")
        self.assertEqual(store.event["task_id"], "T0007")

    async def test_ollama_model_load_duration_reaches_run_ledger(self):
        class EventStore:
            def __init__(self):
                self.events = []

            def append_run_event(self, project_id, event):
                self.events.append(dict(event))
                return True

        store = EventStore()
        model = ParityModel([[
            {"kind": "metrics", "load_duration_ms": 300.0},
            {"kind": "content", "text": "done"},
            {"kind": "done", "message": {}, "tool_calls": []},
        ]])
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                model, Workspace(temp), "test", reflections=False,
                project_store=store, project_id="project-1", no_knowledge=True,
            )
            events = [event async for event in agent.run(
                [{"role": "user", "content": "Say done"}], "Say done", persist=False,
            )]

        self.assertTrue(any(event.get("type") == "model_metrics" for event in events))
        metric_events = [event for event in store.events
                         if event.get("event") == "model_call_metrics"]
        self.assertEqual(len(metric_events), 1)
        self.assertEqual(metric_events[0].get("load_duration_ms"), 300.0)

    async def test_cancelled_model_call_persists_partial_metrics_to_run_ledger(self):
        class EventStore:
            def __init__(self):
                self.events = []

            def append_run_event(self, project_id, event):
                self.events.append({"project_id": project_id, **dict(event)})
                return True

        class PartialModel:
            async def stream_chat(self, **_kwargs):
                yield {"kind": "metrics", "prompt_eval_count": 41,
                       "load_duration_ms": 50.0}
                yield {"kind": "thinking", "text": "partial reasoning"}
                yield {"kind": "content", "text": "not requested after cancel"}

        store = EventStore()
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                PartialModel(), Workspace(temp), "local", reflections=False,
                project_store=store, project_id="project-1", no_knowledge=True,
            )
            agent._active_run_id = "run-cancelled"
            agent._tools_for_task = lambda **_kwargs: []
            stream = agent._call(
                [
                    {"role": "system", "content": "system"},
                    {"role": "user", "content": "Work"},
                ], {}, think=True, temperature=0.2, num_predict=64,
            )
            while True:
                event = await anext(stream)
                if event.get("type") == "thinking":
                    break
            await stream.aclose()

        metric_events = [event for event in store.events
                         if event.get("event") == "model_call_metrics"]
        self.assertEqual(len(metric_events), 1)
        self.assertEqual(metric_events[0].get("outcome"), "cancelled")
        self.assertEqual(metric_events[0].get("prompt_eval_count"), 41)
        self.assertEqual(metric_events[0].get("load_duration_ms"), 50.0)
        self.assertIsNotNone(metric_events[0].get("elapsed_ms"))

    async def test_provider_cancellation_records_metrics_before_propagating(self):
        class EventStore:
            def __init__(self):
                self.events = []

            def append_run_event(self, project_id, event):
                self.events.append({"project_id": project_id, **dict(event)})
                return True

        class CancelledModel:
            async def stream_chat(self, **_kwargs):
                yield {"kind": "metrics", "prompt_eval_count": 73,
                       "prompt_eval_duration_ms": 125.0}
                raise asyncio.CancelledError()

        store = EventStore()
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                CancelledModel(), Workspace(temp), "local", reflections=False,
                project_store=store, project_id="project-1", no_knowledge=True,
            )
            agent._active_run_id = "run-provider-cancelled"
            agent._tools_for_task = lambda **_kwargs: []
            with self.assertRaises(asyncio.CancelledError):
                _ = [event async for event in agent._call(
                    [
                        {"role": "system", "content": "system"},
                        {"role": "user", "content": "Work"},
                    ], {}, think=True, temperature=0.2, num_predict=64,
                )]

        metric_events = [event for event in store.events
                         if event.get("event") == "model_call_metrics"]
        self.assertEqual(len(metric_events), 1)
        self.assertEqual(metric_events[0].get("outcome"), "cancelled")
        self.assertEqual(metric_events[0].get("prompt_eval_count"), 73)
        self.assertEqual(metric_events[0].get("prompt_eval_duration_ms"), 125.0)

    async def test_builtin_test_slash_command_executes_test_tool(self):
        invocation = resolve_slash_invocation(None, "/test tests")
        self.assertIsNotNone(invocation)
        model = ParityModel([[
            {"kind": "tool", "id": "test", "name": "run_tests",
             "arguments": {"path": "tests"}},
        ]])

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            (tests / "test_sample.py").write_text(
                "import unittest\nclass SampleTest(unittest.TestCase):\n"
                "    def test_ok(self): self.assertEqual(2 + 2, 4)\n",
                encoding="utf-8",
            )
            agent = Agent(model, Workspace(root), "test", reflections=False)
            events = [event async for event in agent.run(
                [{"role": "user", "content": "/test tests"}],
                invocation["task"], persist=False,
            )]

        started = [event.get("name") for event in events if event.get("type") == "tool_start"]
        results = [event for event in events if event.get("type") == "tool_result"]
        self.assertEqual(started, ["run_tests"])
        self.assertTrue(results[0]["ok"], results[0].get("preview"))
        self.assertTrue(any(event.get("type") == "done" for event in events))

    async def test_checkpoint_memory_plan_and_write_in_one_agent_run(self):
        task = (
            "Sichere app.py als Checkpoint, merke dir die Regel 'nie zensieren', "
            "zeige den Planstatus und aendere danach app.py."
        )
        model = ParityModel([
            [{"kind": "tool", "id": "cp", "name": "checkpoint_tool",
              "arguments": {"action": "snapshot", "path": "app.py"}}],
            [{"kind": "tool", "id": "mem", "name": "memory_tool",
              "arguments": {"action": "append", "entry": "nie zensieren"}}],
            [{"kind": "tool", "id": "plan", "name": "plan_tool",
              "arguments": {"action": "status"}}],
            [{"kind": "tool", "id": "write", "name": "write_file",
              "arguments": {"path": "app.py", "content": "VALUE = 2\n"}}],
        ])

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            original_hash = hashlib.sha256((root / "app.py").read_bytes()).hexdigest()
            agent = Agent(
                model, Workspace(temp), "test", top_p=0.67, top_k=33, seed=123,
                keep_alive="30m", reflections=False,
            )
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]

            self.assertEqual(
                (root / "app.py").read_text(encoding="utf-8"), "VALUE = 2\n"
            )
            memory = (root / ".infliction" / "memory.md").read_text(encoding="utf-8")
            self.assertIn("nie zensieren", memory)
            checkpoints = store_for(root).list("app.py")
            self.assertTrue(checkpoints)
            self.assertEqual(
                checkpoints[0]["sha256"],
                original_hash,
            )

        ui_actions = [
            event.get("action") for event in events
            if event.get("type") == "ui_action"
        ]
        for expected in ("checkpoint_created", "memory_updated", "show_plan"):
            self.assertIn(expected, ui_actions)
        tools_used = [
            event.get("name") for event in events
            if event.get("type") == "tool_start"
        ]
        self.assertEqual(tools_used[:4], [
            "checkpoint_tool", "memory_tool", "plan_tool", "write_file",
        ])
        self.assertTrue(any(event.get("type") == "final" for event in events))
        self.assertTrue(any(event.get("type") == "done" for event in events))
        self.assertTrue(model.calls)
        self.assertTrue(all(call.get("top_p") == 0.67 for call in model.calls))
        self.assertTrue(all(call.get("top_k") == 33 for call in model.calls))
        self.assertTrue(all(call.get("seed") == 123 for call in model.calls))
        self.assertTrue(all(call.get("keep_alive") == "30m" for call in model.calls))


    async def test_slash_command_runs_through_real_agent(self):
        task = "Nutze den /review Slash-Befehl und zeige danach den Planstatus."
        model = ParityModel([
            [{"kind": "tool", "id": "cmd", "name": "command_tool",
              "arguments": {"action": "run", "name": "review"}}],
            [{"kind": "tool", "id": "plan", "name": "plan_tool",
              "arguments": {"action": "status"}}],
        ])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "command.md").write_text("# Projekt\nLesen.\n", encoding="utf-8")
            agent = Agent(model, Workspace(temp), "test", reflections=False)
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]

        ui_actions = [
            event.get("action") for event in events
            if event.get("type") == "ui_action"
        ]
        self.assertIn("show_commands", ui_actions)
        self.assertIn("show_plan", ui_actions)
        tools_used = [
            event.get("name") for event in events
            if event.get("type") == "tool_start"
        ]
        self.assertEqual(tools_used[:2], ["command_tool", "plan_tool"])
        self.assertTrue(any(event.get("type") == "final" for event in events))


if __name__ == "__main__":
    unittest.main()
