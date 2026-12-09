"""Regressions-Tests fuer die Stabilitaets-Funde des gemeinsamen Kerns.

Diese Tests sichern die Pfade ab, die im 20er-Batch korrigiert wurden:
Ledger-Cache, reservierte Projekt-IDs, Kontextbudget, Tool-Policy-Ausfuehrung,
Fortsetzungs-Anhaenge, Nutzer-Sperren und Server-Transaktionen.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent
import server
from agent import Agent, resolve_task
from projects import ProjectStore
from tools import Workspace


class MemoryVault:
    locked = False

    def encrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)


class ProjectStoreHardeningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patcher = patch("projects._migrate_legacy")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = ProjectStore(MemoryVault(), self.root / "project-store")

    def test_clear_run_events_invalidates_the_cache(self):
        pid = self.store.create("Agent", str(self.root))["id"]
        self.store.append_run_event(pid, {
            "run_id": "run-1", "event": "run_started", "task": "Alt",
        })
        self.assertEqual(len(self.store.get_run_events(pid)), 1)

        self.assertTrue(self.store.clear_run_events(pid))

        self.assertNotIn(pid, self.store._run_event_cache)
        self.assertEqual(self.store.get_run_events(pid), [])

    def test_reserved_project_ids_cannot_delete_the_global_knowledge_file(self):
        knowledge = self.root / "project-store" / "knowledge.enc"
        knowledge.write_bytes(b"global-knowledge-payload")

        self.assertFalse(self.store.delete("knowledge"))
        self.assertFalse(self.store.delete("index"))

        self.assertTrue(knowledge.is_file())
        self.assertEqual(knowledge.read_bytes(), b"global-knowledge-payload")

    def test_delete_removes_the_run_ledger_of_the_project(self):
        pid = self.store.create("Agent", str(self.root))["id"]
        self.store.append_run_event(pid, {"run_id": "run-1", "event": "run_started"})
        runs_file = self.root / "project-store" / f"{pid}.runs.enc"
        self.assertTrue(runs_file.is_file())

        self.assertTrue(self.store.delete(pid))

        self.assertFalse(runs_file.exists())
        self.assertEqual(self.store.get_run_events(pid), [])

    def test_fit_context_never_exceeds_the_budget(self):
        messages = (
            [{"role": "system", "content": "s" * 1000}]
            + [{"role": "user", "content": "task"}]
            + [{"role": "assistant", "content": "a" * 200} for _ in range(100)]
        )
        from projects import tool_schema_context_reserve
        budget = (16384 - 4352) * 2 - tool_schema_context_reserve(12000)

        fitted = ProjectStore.fit_context(
            messages, num_ctx=16384, reserve_tokens=4352,
            extra_context_chars=12000,
        )

        total = sum(len(str(item.get("content") or "")) for item in fitted)
        self.assertLessEqual(total, budget)
        self.assertIn("task", [str(item.get("content")) for item in fitted])


class AgentHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_long_thinking_blocks_stop_as_model_loop(self):
        model_agent = Agent(object(), None, "test", reflections=False)
        repeated = (
            "Ich prüfe zuerst die vorhandenen Dateien und ordne die Anforderungen "
            "anhand der vorhandenen Struktur ein. Danach prüfe ich die Abhängigkeiten "
            "und entscheide den nächsten sinnvollen Schritt. "
        ) * 2
        sink = {"parts": [], "calls": [], "err": None}

        first = [event async for event in model_agent._handle_model_event(
            {"kind": "thinking", "text": repeated}, sink, "test", False,
        )]
        second = [event async for event in model_agent._handle_model_event(
            {"kind": "thinking", "text": repeated}, sink, "test", False,
        )]

        self.assertTrue(any(event.get("type") == "thinking" for event in first))
        self.assertTrue(any(event.get("type") == "error" for event in second))
        self.assertEqual(sink["err"], "repeated_output_loop")

    async def test_distinct_thinking_progress_is_not_misclassified_as_loop(self):
        model_agent = Agent(object(), None, "test", reflections=False)
        sink = {"parts": [], "calls": [], "err": None}

        for text in (
            "Ich prüfe zuerst die Anforderungen und Projektstruktur.",
            "Die vorhandenen Tests zeigen, dass der Parser eine Randbedingung verfehlt.",
            "Ich ergänze nun eine Regression für genau diesen Eingabefall.",
        ):
            events = [event async for event in model_agent._handle_model_event(
                {"kind": "thinking", "text": text}, sink, "test", False,
            )]
            self.assertTrue(any(event.get("type") == "thinking" for event in events))

        self.assertIsNone(sink["err"])

    async def test_thinking_loop_split_across_stream_chunks_is_detected(self):
        model_agent = Agent(object(), None, "test", reflections=False)
        sink = {"parts": [], "calls": [], "err": None}
        sentence = (
            "Ich prüfe die Anforderungen und die Projektstruktur gründlich, "
            "bevor ich den nächsten Schritt auswähle. "
        )
        stream = sentence * 3
        chunks = [stream[index:index + 37] for index in range(0, len(stream), 37)]

        for chunk in chunks:
            events = [event async for event in model_agent._handle_model_event(
                {"kind": "thinking", "text": chunk}, sink, "test", False,
            )]
            if sink["err"]:
                break

        self.assertEqual(sink["err"], "repeated_output_loop")
        self.assertTrue(any(event.get("type") == "error" for event in events))

    async def test_provider_reset_clears_thinking_loop_window(self):
        model_agent = Agent(object(), None, "test", reflections=False)
        repeated = (
            "Ich prüfe zuerst die vorhandenen Dateien und ordne die Anforderungen "
            "anhand der vorhandenen Struktur ein. Danach prüfe ich die Abhängigkeiten "
            "und entscheide den nächsten sinnvollen Schritt. "
        ) * 2
        sink = {"parts": [], "calls": [], "err": None}
        async for _ in model_agent._handle_model_event(
            {"kind": "thinking", "text": repeated}, sink, "test", False,
        ):
            pass
        async for _ in model_agent._handle_model_event(
            {"kind": "reset"}, sink, "fallback", False,
        ):
            pass
        events = [event async for event in model_agent._handle_model_event(
            {"kind": "thinking", "text": repeated}, sink, "fallback", False,
        )]

        self.assertIsNone(sink["err"])
        self.assertTrue(any(event.get("type") == "thinking" for event in events))

    def test_acknowledgement_addendum_keeps_extra_instructions(self):
        messages = [
            {"role": "user", "content": "Erstelle app.py."},
            {"role": "assistant", "content": "Die Aufgabe bleibt offen: README fehlt."},
            {"role": "user", "content": "Mach weiter, aber erstelle auch README.md"},
        ]

        resolved = resolve_task(messages, messages[-1]["content"])

        self.assertIn("Erstelle app.py.", resolved)
        self.assertIn("erstelle auch README.md", resolved)

    def test_tests_are_locked_in_english_and_german(self):
        for text in (
            "Do not edit the tests.",
            "Ändere die Tests nicht.",
            "Tests müssen unverändert bleiben.",
        ):
            with self.subTest(text=text):
                self.assertTrue(agent._tests_are_locked(text))
        self.assertFalse(agent._tests_are_locked("Erstelle app.py."))

    def test_explanation_request_without_file_negation_is_not_a_write_task(self):
        self.assertFalse(agent._requires_file_change(
            "Erstelle keine Dateien, erkläre nur den Aufbau von app.py."
        ))
        self.assertTrue(agent._requires_file_change(
            "Erstelle keine Dateien, sondern ändere app.py."
        ))
        self.assertTrue(agent._requires_file_change(
            "Update architecture.md to explain Discord integration options."
        ))

    def test_textual_tool_recovery_validates_schema_types(self):
        string_schema = [{
            "function": {
                "name": "read_file",
                "parameters": {"properties": {"path": {"type": "string"}}},
            },
        }]
        union_schema = [{
            "function": {
                "name": "read_file",
                "parameters": {"properties": {
                    "path": {"type": ["string", "integer"]},
                }},
            },
        }]

        self.assertEqual(
            agent._recover_textual_tool_calls("read_file(path=123)", string_schema),
            [],
        )
        self.assertEqual(
            len(agent._recover_textual_tool_calls(
                "read_file(path='a.py')", string_schema,
            )),
            1,
        )
        self.assertEqual(
            len(agent._recover_textual_tool_calls("read_file(path=123)", union_schema)),
            1,
        )

    async def test_model_events_block_tools_outside_the_policy(self):
        model_agent = Agent(object(), None, "test", reflections=False)
        sink = {"parts": [], "calls": [], "err": None}

        events = [event async for event in model_agent._handle_model_event(
            {"kind": "tool", "id": "t1", "name": "write_file",
             "arguments": {"path": "x", "content": "y"}},
            sink, "test", False, set(agent._READONLY_REA_TOOLS),
        )]

        self.assertEqual(sink["calls"], [])
        self.assertTrue(any("blockiert" in str(event.get("text") or "") for event in events))

    async def test_offered_mcp_tool_passes_the_model_event_allowlist(self):
        """Runde 18: MCP-Schemas sind in `call_tools`, aber nicht in TOOL_SCHEMAS."""
        import mcp_client
        from types import SimpleNamespace

        schema = {"type": "function", "function": {
            "name": "mcp__forum__search", "description": "[MCP:forum] Suche",
            "parameters": {"type": "object", "properties": {}},
        }}

        class McpModel:
            def __init__(self):
                self.offered = []

            async def stream_chat(self, **kwargs):
                self.offered = kwargs.get("tools") or []
                yield {"kind": "tool", "id": "t1", "name": "mcp__forum__search",
                       "arguments": {"q": "ETW"}}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as tmp:
            model = McpModel()
            agent_instance = Agent(model, Workspace(tmp), "test", reflections=False)
            task = "Suche im MCP-Forum nach ETW."
            agent_instance.current_task = task
            sink = {}
            manager = SimpleNamespace(schemas_for=lambda root: [schema])
            with patch.object(mcp_client, "MCP_MANAGER", manager):
                events = [event async for event in agent_instance._call(
                    [{"role": "user", "content": task}], sink,
                    think=False, temperature=0.1,
                )]

            self.assertTrue(any(
                s.get("function", {}).get("name") == "mcp__forum__search"
                for s in model.offered
            ))
            self.assertEqual(
                [c.get("name") for c in sink.get("calls", [])],
                ["mcp__forum__search"],
            )
            self.assertFalse(any(
                "Nicht angebotenes Werkzeug" in str(event.get("text") or "")
                for event in events
            ))

    async def test_model_cannot_execute_registered_tool_that_was_not_offered(self):
        class UnexpectedTestRunner:
            def __init__(self):
                self.offered = []

            async def stream_chat(self, **kwargs):
                self.offered = kwargs.get("tools") or []
                yield {"kind": "tool", "id": "t1", "name": "run_tests",
                       "arguments": {"path": "."}}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as tmp:
            model = UnexpectedTestRunner()
            agent_instance = Agent(model, Workspace(tmp), "test", reflections=False)
            task = "Inspect this browser app."
            agent_instance.current_task = task
            sink = {}
            events = [event async for event in agent_instance._call(
                [{"role": "user", "content": task}], sink,
                think=False, temperature=0.1,
            )]

        offered_names = {
            schema.get("function", {}).get("name")
            for schema in model.offered
        }
        self.assertNotIn("run_tests", offered_names)
        self.assertEqual(sink.get("calls", []), [])
        self.assertTrue(any(
            "Nicht angebotenes Werkzeug" in str(event.get("text") or "")
            for event in events
        ))

    async def test_node_check_is_allowed_after_repeated_read_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent_instance = Agent(None, Workspace(tmp), "test", reflections=False)
            agent_instance.current_task = "Repair the application and verify the tests."
            messages = [{
                "role": "user",
                "content": "INTERNAL REPEATED READ ACTION RECOVERY: Run a check now.",
            }]
            call = {
                "id": "node-check", "name": "run_project_check",
                "arguments": {"system": "node", "action": "test", "path": "."},
            }
            with patch("agent.run_tool", return_value=(True, "TESTS BESTANDEN")):
                events = [event async for event in agent_instance._exec_tools(
                    messages, [call],
                )]

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"], result.get("preview"))
        self.assertEqual(result.get("id"), "node-check")

    async def test_ranged_read_reuses_full_file_content_already_in_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent_instance = Agent(None, Workspace(tmp), "test", reflections=False)
            agent_instance.current_task = "Inspect this project."
            Path(tmp, "app.js").write_text("FULL FILE CONTENT", encoding="utf-8")
            cached_output = (
                "--- app.js | Zeilen 1-1 von 1 ---\n"
                "     1| FULL FILE CONTENT"
            )
            agent_instance._remember_successful_file_read("app.js", cached_output)
            call = {
                "id": "read-range", "name": "read_file",
                "arguments": {"path": "app.js", "offset": 1, "limit": 50},
            }
            with patch("agent.run_tool", side_effect=AssertionError(
                    "cached file should not be reread")):
                events = [event async for event in agent_instance._exec_tools(
                    [{"role": "user", "content": "Inspect this project."}], [call],
                )]

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"], result.get("preview"))
        self.assertEqual(result["preview"], cached_output)

    async def test_reflection_cannot_execute_any_tool(self):
        model_agent = Agent(object(), None, "test", reflections=False)
        sink = {"parts": [], "calls": [], "err": None}

        events = [event async for event in model_agent._handle_model_event(
            {"kind": "tool", "id": "t1", "name": "read_file",
             "arguments": {"path": "x"}},
            sink, "test", False, set(),
        )]

        self.assertEqual(sink["calls"], [])
        self.assertTrue(any("blockiert" in str(event.get("text") or "") for event in events))

    async def test_readonly_rea_run_never_executes_a_write_tool(self):
        class WriteDespiteReadonly:
            def __init__(self):
                self.calls = 0

            async def stream_chat(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield {"kind": "tool", "id": "t1", "name": "write_file",
                           "arguments": {"path": "note.txt", "content": "x"}}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                else:
                    yield {"kind": "content", "text": "Nur Analyse, keine Aenderung."}
                    yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as tmp:
            model = WriteDespiteReadonly()
            model_agent = Agent(model, Workspace(tmp), "test", reflections=False)
            task = "REA Triage des laufenden Prozesses, schreibe keine Dateien."
            self.assertTrue(agent._is_readonly_rea_task(task))

            executed = []

            def guarded_run_tool(workspace, name, args):
                executed.append(name)
                if name == "write_file":
                    raise AssertionError(
                        "Schreibwerkzeug wurde trotz Read-only-REA ausgefuehrt."
                    )
                return True, ""

            with patch("agent.run_tool", side_effect=guarded_run_tool):
                events = [event async for event in model_agent.run(
                    [{"role": "user", "content": task}], task, persist=False,
                )]

            self.assertNotIn("write_file", executed)
            self.assertTrue(any(
                "blockiert" in str(event.get("text") or "") for event in events
            ))

    def test_contact_form_validation_uses_the_filtered_website_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "index.html").write_text(
                '<form id="contactForm"><input name="email">'
                '<textarea name="message"></textarea></form>'
                '<script src="script.js"></script>',
                encoding="utf-8",
            )
            Path(tmp, "about.html").write_text("<p>About</p>", encoding="utf-8")
            Path(tmp, "script.js").write_text(
                "document.getElementById('contactForm')", encoding="utf-8",
            )

            model_agent = Agent(object(), Workspace(tmp), "test")
            gaps = model_agent._validate_website_artifacts(
                "Create a website with a contact form."
            )

        self.assertFalse(any("eindeutige ID" in gap for gap in gaps))
        self.assertFalse(any("tatsächliche" in gap for gap in gaps))


class ServerHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / "workspace-a").mkdir()
        (root / "workspace-b").mkdir()
        with patch("projects._migrate_legacy"):
            self.store = ProjectStore(MemoryVault(), root / "project-store")
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )
        self.addAsyncCleanup(self.client.aclose)
        for target, name, value in (
            (server, "projects", self.store),
            (server, "vault", MemoryVault()),
            (server, "ws", Workspace(str(root / "workspace-a"))),
        ):
            override = patch.object(target, name, value)
            override.start()
            self.addCleanup(override.stop)
        self.root = root

    async def test_project_create_reads_the_tree_before_switching_state(self):
        calls = []
        real_create = self.store.create

        def tracked_create(*args, **kwargs):
            calls.append("create")
            return real_create(*args, **kwargs)

        def tracked_tree(workspace, *args, **kwargs):
            calls.append("tree")
            return []

        with patch.object(server, "tree", tracked_tree), \
                patch.object(self.store, "create", tracked_create):
            response = await self.client.post("/api/projects", json={
                "name": "Ordered", "workspace": str(self.root / "workspace-b"),
            })

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(calls, ["tree", "create"])
        self.assertIsNotNone(self.store.active)

    async def test_chat_requires_an_active_project(self):
        self.store.set_active(None)

        response = await self.client.post("/api/chat", json={"message": "Hallo"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("Kein aktives Projekt", response.text)

    async def test_deleting_the_active_project_restores_a_valid_workspace(self):
        first = await self.client.post("/api/projects", json={
            "name": "A", "workspace": str(self.root / "workspace-a"),
        })
        second = await self.client.post("/api/projects", json={
            "name": "B", "workspace": str(self.root / "workspace-b"),
        })
        first_id = first.json()["project"]["id"]
        second_id = second.json()["project"]["id"]

        response = await self.client.delete(f"/api/projects/{first_id}")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["active"], second_id)
        self.assertEqual(server.ws.root, Path(self.root / "workspace-b").resolve())
        self.assertIsNone(self.store.get(first_id))

    async def test_create_path_rejects_binary_file_suffix(self):
        """Runde 22: /api/create darf den Workspace-Binaer-Guard nicht umgehen."""
        response = await self.client.post("/api/create", json={
            "path": "_GTAProcess.exe", "type": "file",
        })
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("Binärdatei", response.json()["detail"])
        self.assertFalse((self.root / "workspace-a" / "_GTAProcess.exe").exists())

    async def test_create_path_honours_trailing_separators(self):
        folder = await self.client.post("/api/create", json={
            "path": "neuer-ordner/", "type": None,
        })
        file_result = await self.client.post("/api/create", json={
            "path": "notizen.txt", "type": None,
        })

        self.assertEqual(folder.status_code, 200, folder.text)
        self.assertEqual(folder.json()["type"], "dir")
        self.assertTrue((self.root / "workspace-a" / "neuer-ordner").is_dir())
        self.assertEqual(file_result.status_code, 200, file_result.text)
        self.assertEqual(file_result.json()["type"], "file")
        self.assertTrue((self.root / "workspace-a" / "notizen.txt").is_file())

    async def test_tree_all_returns_the_full_workspace_for_quick_open(self):
        nested = self.root / "workspace-a" / "docs" / "deep"
        nested.mkdir(parents=True)
        (nested / "hidden.md").write_text("deep file", encoding="utf-8")

        response = await self.client.get("/api/tree/all")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("hidden.md", response.text)


if __name__ == "__main__":
    unittest.main()
