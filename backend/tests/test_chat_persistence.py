import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server
from projects import ProjectStore, bound_message_history


class ChatPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_graceful_chat_cancel_returns_and_persists_the_partial_answer(self):
        with tempfile.TemporaryDirectory() as temp:
            saved = []
            release = asyncio.Event()

            class Store:
                active = "project-test"

                def get(self, _pid):
                    return {"workspace": temp, "messages": []}

                def save_messages(self, _pid, messages):
                    saved[:] = messages
                    return True

            class CooperativeAgent:
                def __init__(self, **_kwargs):
                    self.cancelled = False

                def request_cancel(self):
                    self.cancelled = True
                    release.set()

                async def run(self, messages, _task, persist=True):
                    yield {"type": "content", "text": "Partial answer"}
                    await release.wait()
                    final = "[Antwort abgebrochen]\nPartial answer"
                    yield {"type": "final", "text": final, "cancelled": True, "gaps": 1}
                    yield {"type": "messages", "messages": [
                        *messages, {"role": "assistant", "content": final},
                    ]}

            with patch.object(server, "projects", Store()), \
                    patch.object(server, "vault", SimpleNamespace(locked=False)), \
                    patch.object(server, "Agent", CooperativeAgent):
                response = await server.chat(server.ChatRequest(
                    message="Continue", project_id="project-test",
                ))
                stream = response.body_iterator
                first = await stream.__anext__()
                self.assertIn('"type": "content"', first)
                result = await server.cancel_chat(server.ChatControlRequest(
                    project_id="project-test",
                ))
                rest = [chunk async for chunk in stream]

        output = first + "".join(rest)
        self.assertTrue(result["graceful"])
        self.assertIn('"cancelled": true', output)
        self.assertIn("Partial answer", output)
        self.assertIn({"role": "assistant", "content": "[Antwort abgebrochen]\nPartial answer"}, saved)

    async def test_cancel_requests_graceful_agent_stop_without_cancelling_stream_task(self):
        class AgentHandle:
            cancelled = False

            def request_cancel(self):
                self.cancelled = True

        agent = AgentHandle()
        task = asyncio.create_task(asyncio.sleep(60))
        try:
            with patch.dict(server._CHAT_TASKS, {"project-test": task}), \
                    patch.dict(server._CHAT_AGENTS, {"project-test": agent}), \
                    patch.object(server, "projects", SimpleNamespace(active="project-test")):
                result = await server.cancel_chat(server.ChatControlRequest(
                    project_id="project-test",
                ))

            self.assertTrue(result["graceful"])
            self.assertTrue(agent.cancelled)
            self.assertFalse(task.cancelled())
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_cancel_before_agent_registration_is_cooperative(self):
        task = asyncio.create_task(asyncio.sleep(60))
        cancel_request = asyncio.Event()
        try:
            with patch.dict(server._CHAT_TASKS, {"project-test": task}), \
                    patch.dict(server._CHAT_CANCEL_REQUESTS, {"project-test": cancel_request}), \
                    patch.object(server, "projects", SimpleNamespace(active="project-test")):
                result = await server.cancel_chat(server.ChatControlRequest(
                    project_id="project-test",
                ))

            self.assertTrue(result["graceful"])
            self.assertTrue(cancel_request.is_set())
            self.assertFalse(task.cancelled())
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_chat_rejects_a_deleted_or_unknown_project_before_streaming(self):
        class Store:
            active = None

            def get(self, _pid):
                return None

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)):
            with self.assertRaises(server.HTTPException) as error:
                await server.chat(server.ChatRequest(
                    message="Continue my task", project_id="deleted-project",
                ))

        self.assertEqual(error.exception.status_code, 404)

    async def test_chat_uses_the_requested_projects_workspace_not_the_global_active_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            project_workspace = Path(temp) / "requested-project"
            active_workspace = Path(temp) / "another-active-project"
            project_workspace.mkdir()
            active_workspace.mkdir()
            captured = []
            saved_chat_settings = []

            class Store:
                active = "another-project"

                def get(self, _pid):
                    return {"workspace": str(project_workspace), "messages": []}

                def save_messages(self, _pid, _messages):
                    return True

                def save_chat_settings(self, pid, settings):
                    saved_chat_settings.append((pid, settings))
                    return True

            class CaptureAgent:
                def __init__(self, *, workspace, **_kwargs):
                    captured.append(workspace.root)

                async def run(self, messages, _task, persist=True):
                    yield {"type": "final", "text": "Done."}
                    yield {"type": "messages", "messages": messages}

            with patch.object(server, "projects", Store()), \
                    patch.object(server, "vault", SimpleNamespace(locked=False)), \
                    patch.object(server, "ws", server.Workspace(str(active_workspace))), \
                    patch.object(server, "Agent", CaptureAgent):
                response = await server.chat(server.ChatRequest(
                    message="Continue", project_id="requested-project",
                    model="ollama::qwythos:latest", think=True,
                    thinking_depth="extended", reflections=False,
                    temperature=0.3,
                ))
                async for _ in response.body_iterator:
                    pass

        self.assertEqual(captured, [project_workspace.resolve()])
        self.assertEqual(saved_chat_settings, [(
            "requested-project", {
                "model": "ollama::qwythos:latest", "think": True,
                "thinking_depth": "extended", "reflections": False,
                "review_with_second_model": False, "offline_inference": False,
                "temperature": 0.3, "top_p": 0.9, "top_k": 40,
                "seed": None, "num_ctx": 32768, "keep_alive": server.DEFAULT_OLLAMA_KEEP_ALIVE,
                "run_timeout": None, "stall_timeout": None,
            },
        )])

    async def test_acknowledgement_resumes_previous_pending_task(self):
        calls = []

        class Store:
            active = "project-test"

            def get(self, _pid):
                return {"messages": self.get_messages(_pid)}

            def get_messages(self, _pid):
                return [
                    {"role": "user", "content": "Create a Discord bot with a /ping command."},
                    {"role": "assistant", "content": "I need to inspect the project files before I can finish."},
                ]

            def save_messages(self, _pid, _messages):
                return True

        class CaptureAgent:
            def __init__(self, **_kwargs):
                pass

            async def run(self, messages, task, persist=True):
                calls.append(task)
                yield {"type": "final", "text": "Continued."}
                yield {"type": "messages", "messages": messages}

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent", CaptureAgent):
            response = await server.chat(server.ChatRequest(
                message="okay mach", project_id="project-test",
            ))
            async for _ in response.body_iterator:
                pass

        self.assertEqual(calls, [
            "Create a Discord bot with a /ping command.\n\nNutzer hat die Fortsetzung bestaetigt. Fuehre jetzt die angekuendigte Aufgabe vollstaendig aus.",
        ])

    async def test_answer_to_followup_is_combined_with_pending_task(self):
        calls = []

        class Store:
            active = "project-test"

            def get(self, _pid):
                return {"messages": self.get_messages(_pid)}

            def get_messages(self, _pid):
                return [
                    {"role": "user", "content": "Create a small desktop app."},
                    {"role": "assistant", "content": "Which language should I use?"},
                ]

            def save_messages(self, _pid, _messages):
                return True

        class CaptureAgent:
            def __init__(self, **_kwargs):
                pass

            async def run(self, _messages, task, persist=True):
                calls.append(task)
                yield {"type": "final", "text": "Continued."}
                yield {"type": "messages", "messages": []}

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent", CaptureAgent):
            response = await server.chat(server.ChatRequest(
                message="Use Python", project_id="project-test",
            ))
            async for _ in response.body_iterator:
                pass

        self.assertEqual(len(calls), 1)
        self.assertIn("Create a small desktop app.", calls[0])
        self.assertIn("Antwort des Nutzers auf Rueckfrage des Assistenten:", calls[0])
        self.assertIn("Use Python", calls[0])
        self.assertIn("Setze den Auftrag fort", calls[0])

    async def test_workspace_switch_updates_active_project_workspace(self):
        calls = []

        class Store:
            active = "project-test"

            def update_workspace(self, pid, path):
                calls.append((pid, path))
                return True

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(server, "projects", Store()):
            result = await server.set_workspace(server.FilePath(path=temp))

        self.assertEqual(result["workspace"], str(Path(temp).resolve()))
        self.assertEqual(calls, [("project-test", str(Path(temp).resolve()))])

    def test_reasoning_defaults_to_automatic_policy(self):
        self.assertIsNone(server.ChatRequest(message="test").think)

    def test_chat_history_accepts_structured_tool_calls(self):
        request = server.ChatRequest(message="follow up", history=[
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "call_1",
                "function": {"name": "web_search", "arguments": {"query": "asyncio"}},
            }]},
        ])

        self.assertEqual(request.history[0]["tool_calls"][0]["function"]["name"], "web_search")

    def test_history_limits_do_not_leave_orphaned_tool_results(self):
        cases = (
            (server._bound_chat_messages, server.MAX_CHAT_HISTORY_MESSAGES - 2),
            (ProjectStore._bound_messages, 598),
        )
        for bound, trailing_users in cases:
            with self.subTest(limit=trailing_users + 3):
                messages = [
                    {"role": "system", "content": "system"},
                    {"role": "assistant", "content": "", "tool_calls": [{
                        "id": "trimmed-call",
                        "function": {"name": "inspect", "arguments": {}},
                    }]},
                    {"role": "tool", "tool_call_id": "trimmed-call",
                     "name": "inspect", "content": "result"},
                    *({"role": "user", "content": f"later-{index}"}
                      for index in range(trailing_users)),
                ]

                bounded = bound(messages)
                call_ids = {
                    str(call.get("id") or "")
                    for message in bounded if message.get("role") == "assistant"
                    for call in message.get("tool_calls") or []
                }
                result_ids = {
                    str(message.get("tool_call_id") or "")
                    for message in bounded if message.get("role") == "tool"
                }

                self.assertEqual(call_ids, result_ids)
                self.assertNotIn("trimmed-call", result_ids)
                self.assertIn(f"later-{trailing_users - 1}", [
                    message.get("content") for message in bounded
                ])

    def test_history_byte_limit_handles_oversized_single_tool_call(self):
        bounded = bound_message_history([{
            "role": "assistant", "content": "", "tool_calls": [{
                "id": "oversized-call",
                "function": {"name": "inspect", "arguments": {"query": "x" * 5000}},
            }],
        }], max_messages=10, max_bytes=512)

        self.assertLessEqual(
            len(json.dumps(bounded, ensure_ascii=False).encode("utf-8")), 512,
        )
        self.assertFalse(any(message.get("tool_calls") for message in bounded))

    def test_history_message_limit_keeps_whole_recent_user_turns(self):
        bounded = bound_message_history([
            {"role": "system", "content": "system"},
            {"role": "user", "content": "old request"},
            {"role": "assistant", "content": "old answer"},
            {"role": "user", "content": "new request"},
            {"role": "assistant", "content": "new answer"},
            {"role": "user", "content": "latest request"},
        ], max_messages=5, max_bytes=10_000)

        non_system = [message for message in bounded if message.get("role") != "system"]
        self.assertEqual(non_system[0]["role"], "user")
        self.assertEqual(non_system[0]["content"], "new request")
        self.assertIn("new answer", [message.get("content") for message in bounded])
        self.assertIn("latest request", [message.get("content") for message in bounded])

    def test_chat_context_defaults_to_local_model_budget(self):
        # 8k reicht nicht: die Tool-Schemas allein verbrauchen ~18k Zeichen.
        self.assertEqual(server.ChatRequest(message="test").num_ctx, 32768)
        self.assertEqual(server._effective_num_ctx(8192), 16384)
        self.assertEqual(server._effective_num_ctx(32768), 32768)
        self.assertEqual(server._effective_num_ctx(500000), 131072)

    def test_chat_keep_alive_is_bounded_and_defaults_to_balanced_retention(self):
        self.assertEqual(server.ChatRequest(message="test").keep_alive, "10m")
        self.assertEqual(server.ChatRequest(message="test", keep_alive="30m").keep_alive, "30m")
        with self.assertRaises(ValidationError):
            server.ChatRequest(message="test", keep_alive="-1")

    def test_second_model_review_is_off_by_default(self):
        self.assertFalse(server.ChatRequest(message="test").review_with_second_model)

    async def test_cancelled_stream_saves_partial_answer_and_history(self):
        saved = []
        checkpoint = []

        class Store:
            active = None

            def get(self, _pid):
                return {"messages": self.get_messages(_pid)}

            def get_messages(self, _pid):
                return [{"role": "user", "content": "Earlier question"}]

            def save_messages(self, _pid, messages):
                snapshot = list(messages)
                saved[:] = snapshot
                checkpoint.append(snapshot)
                return True

        class PartialAgent:
            def __init__(self, **_kwargs):
                pass

            async def run(self, _messages, _task, persist=True):
                yield {"type": "content", "text": "Partial answer"}
                await asyncio.sleep(60)

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent", PartialAgent):
            response = await server.chat(server.ChatRequest(
                message="Current question", project_id="project-test",
            ))
            stream = response.body_iterator
            await stream.__anext__()
            await stream.aclose()

        self.assertTrue(checkpoint)
        self.assertIn({"role": "user", "content": "Current question"}, checkpoint[0])
        self.assertIn(
            {"role": "assistant", "content": "[Antwort abgebrochen]\nPartial answer"},
            saved,
        )
        self.assertIn({"role": "user", "content": "Earlier question"}, saved)
        self.assertIn({"role": "user", "content": "Current question"}, saved)

    async def test_provider_reset_discards_aborted_text_from_previous_provider(self):
        saved = []

        class Store:
            active = None

            def get(self, _pid):
                return {"messages": []}

            def save_messages(self, _pid, messages):
                saved[:] = messages
                return True

        class SwitchingAgent:
            def __init__(self, **_kwargs):
                pass

            async def run(self, _messages, _task, persist=True):
                yield {"type": "content", "text": "Old provider. "}
                yield {"type": "provider_reset"}
                yield {"type": "content", "text": "New provider."}
                await asyncio.sleep(60)

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent", SwitchingAgent):
            response = await server.chat(server.ChatRequest(
                message="Current question", project_id="project-test",
            ))
            stream = response.body_iterator
            for _ in range(3):
                await stream.__anext__()
            await stream.aclose()

        self.assertIn(
            {"role": "assistant", "content": "[Antwort abgebrochen]\nNew provider."},
            saved,
        )
        self.assertFalse(any(
            m.get("content") == "[Antwort abgebrochen]\nOld provider. New provider."
            for m in saved
        ))

    async def test_cancelled_consumer_task_persists_partial_answer_before_exit(self):
        saved = []
        checkpoint = asyncio.Event()

        class Store:
            active = None

            def get(self, _pid):
                return {"messages": [{"role": "user", "content": "Earlier question"}]}

            def save_messages(self, _pid, messages):
                saved[:] = messages
                return True

        class PartialAgent:
            def __init__(self, **_kwargs):
                pass

            async def run(self, _messages, _task, persist=True):
                yield {"type": "content", "text": "Partial answer"}
                await checkpoint.wait()

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent", PartialAgent):
            response = await server.chat(server.ChatRequest(
                message="Current question", project_id="project-test",
            ))
            received = asyncio.Event()

            async def consume():
                async for _ in response.body_iterator:
                    received.set()

            consumer = asyncio.create_task(consume())
            await asyncio.wait_for(received.wait(), timeout=1)
            consumer.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await consumer

        self.assertIn(
            {"role": "assistant", "content": "[Antwort abgebrochen]\nPartial answer"},
            saved,
        )
        self.assertIn({"role": "user", "content": "Current question"}, saved)
