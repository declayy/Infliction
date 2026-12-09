"""Tests fuer die Agent-Steuerung von UI, Projekten, Review und Browser."""
from __future__ import annotations

import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import call, patch

from tools import (
    CONTEXT_TOOLS, TOOL_FUNCS, TOOL_SCHEMAS, ToolContext, Workspace,
    own_source_root, run_tool, take_ui_action, ui_result,
)


class MemoryVault:
    locked = False

    def encrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)


def _schema_names():
    return {schema["function"]["name"] for schema in TOOL_SCHEMAS}


class ToolRegistrationTests(unittest.TestCase):
    def test_new_tools_registered(self):
        names = _schema_names()
        for name in (
            "ui_control", "project_control", "self_review", "browser_control",
            "decision_record_tool", "knowledge_graph_tool", "error_history_tool",
            "solution_history_tool",
            "run_log_tool",
            "wsl_tool",
        ):
            self.assertIn(name, names)
            self.assertIn(name, TOOL_FUNCS)
            self.assertIn(name, CONTEXT_TOOLS)

    def test_mutating_tools_use_authoritative_policy(self):
        from agent import MUTATING_TOOLS
        from analysis_policy import MUTATING_TOOLS as POLICY_MUTATING

        self.assertEqual(MUTATING_TOOLS, frozenset(POLICY_MUTATING))
        self.assertIn("run_project_check", MUTATING_TOOLS)
        self.assertIn("shell_tool", MUTATING_TOOLS)
        self.assertIn("lab_control", MUTATING_TOOLS)

    def test_mutation_tracking_respects_tool_actions(self):
        from analysis_policy import is_mutating_call

        self.assertFalse(is_mutating_call("project_control", {"action": "list"}))
        self.assertTrue(is_mutating_call("project_control", {"action": "knowledge_add"}))
        self.assertFalse(is_mutating_call("memory_tool", {"action": "read"}))
        self.assertFalse(is_mutating_call("memory_tool", {"action": "search_history"}))
        self.assertFalse(is_mutating_call("memory_tool", {"action": "consolidation_candidates"}))
        self.assertTrue(is_mutating_call("memory_tool", {"action": "append"}))
        self.assertTrue(is_mutating_call("memory_tool", {"action": "edit_entry"}))
        self.assertTrue(is_mutating_call("memory_tool", {"action": "delete_entry"}))
        self.assertFalse(is_mutating_call("decision_record_tool", {"action": "list"}))
        self.assertTrue(is_mutating_call("decision_record_tool", {"action": "create"}))
        self.assertFalse(is_mutating_call("knowledge_graph_tool", {"action": "list"}))
        self.assertFalse(is_mutating_call("knowledge_graph_tool", {"action": "search"}))
        self.assertFalse(is_mutating_call("knowledge_graph_tool", {"action": "traverse"}))
        self.assertFalse(is_mutating_call("vector_tool", {"action": "query"}))
        self.assertFalse(is_mutating_call("vector_tool", {"action": "evaluate"}))
        self.assertFalse(is_mutating_call("vector_tool", {"action": "collections"}))
        self.assertTrue(is_mutating_call("vector_tool", {"action": "index"}))
        self.assertTrue(is_mutating_call("vector_tool", {"action": "clear"}))
        self.assertTrue(is_mutating_call("knowledge_graph_tool", {"action": "upsert_entity"}))
        self.assertTrue(is_mutating_call("knowledge_graph_tool", {"action": "upsert_relation"}))
        self.assertTrue(is_mutating_call("knowledge_graph_tool", {"action": "invalidate_source"}))
        self.assertFalse(is_mutating_call("error_history_tool", {"action": "search"}))
        self.assertTrue(is_mutating_call("error_history_tool", {"action": "assess"}))
        self.assertFalse(is_mutating_call("solution_history_tool", {"action": "search"}))
        self.assertTrue(is_mutating_call("solution_history_tool", {"action": "record"}))
        self.assertFalse(is_mutating_call("checkpoint_tool", {"action": "list"}))
        self.assertTrue(is_mutating_call("checkpoint_tool", {"action": "rewind"}))
        self.assertFalse(is_mutating_call("process_tool", {"action": "list"}))
        self.assertTrue(is_mutating_call("process_tool", {"action": "stop"}))
        self.assertFalse(is_mutating_call("environment_tool", {"action": "venv_list"}))
        self.assertFalse(is_mutating_call("environment_tool", {"action": "venv_inspect"}))
        self.assertTrue(is_mutating_call("environment_tool", {"action": "venv_create"}))
        self.assertTrue(is_mutating_call("environment_tool", {"action": "venv_activate"}))
        self.assertTrue(is_mutating_call("environment_tool", {"action": "venv_deactivate"}))
        self.assertTrue(is_mutating_call("environment_tool", {"action": "venv_remove"}))
        self.assertTrue(is_mutating_call("write_file", {"path": "a.txt"}))
        self.assertFalse(is_mutating_call("archive_tool", '{"action":"list"}'))

    def test_slow_tool_runs_off_event_loop(self):
        import asyncio
        import threading

        from agent import Agent

        async def scenario(root):
            agent = Agent(object(), Workspace(root), "test", reflections=False)
            started = threading.Event()
            release = threading.Event()
            heartbeat = asyncio.Event()

            def slow_tool(*_args, **_kwargs):
                started.set()
                release.wait(3)
                return True, "done"

            async def pulse():
                await asyncio.sleep(0.01)
                heartbeat.set()

            with patch("agent.run_tool", side_effect=slow_tool):
                execution = asyncio.create_task(_collect(agent, [{
                    "id": "slow", "name": "read_file", "arguments": {"path": "sample.txt"},
                }]))
                pulse_task = asyncio.create_task(pulse())
                started_ok = await asyncio.to_thread(started.wait, 1)
                self.assertTrue(started_ok, "slow tool did not start")
                await asyncio.wait_for(heartbeat.wait(), 1)
                release.set()
                events = await asyncio.wait_for(execution, 2)
                await pulse_task
            return events

        with tempfile.TemporaryDirectory() as temp:
            events = asyncio.run(scenario(temp))
        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"])
        self.assertEqual(result["preview"], "done")

    def test_memory_tool_schema_exposes_paging_and_entry_edits(self):
        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "memory_tool"
        )
        parameters = schema["parameters"]["properties"]
        self.assertIn("edit_entry", parameters["action"]["enum"])
        self.assertIn("delete_entry", parameters["action"]["enum"])
        self.assertIn("consolidation_candidates", parameters["action"]["enum"])
        self.assertEqual(parameters["limit"]["maximum"], 3500)
        self.assertIn("next_offset", schema["description"])
        for field in ("source", "version", "locator", "valid_until", "include_expired"):
            self.assertIn(field, parameters)

    def test_knowledge_graph_schema_exposes_evidence_invalidation(self):
        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "knowledge_graph_tool"
        )
        parameters = schema["parameters"]["properties"]
        self.assertIn("invalidate_source", parameters["action"]["enum"])
        self.assertIn("traverse", parameters["action"]["enum"])
        self.assertEqual(parameters["depth"]["maximum"], 5)
        self.assertEqual(parameters["direction"]["enum"], ["out", "in", "both"])
        for field in (
            "source_ref", "source_kind", "source_version", "source_locator",
            "source_content_sha256", "reason",
        ):
            self.assertIn(field, parameters)

    def test_decision_record_schema_requires_complete_content(self):
        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "decision_record_tool"
        )
        parameters = schema["parameters"]["properties"]
        for field in (
            "decision_context", "decision", "alternatives", "rationale", "consequences",
        ):
            self.assertIn(field, parameters)
        self.assertIn("create", parameters["action"]["enum"])

    def test_platform_mutation_tracking_covers_mixed_and_conditional_tools(self):
        from analysis_policy import is_mutating_call

        cases = [
            ("archive_tool", {"action": "list"}, False),
            ("archive_tool", {}, False),
            ("archive_tool", {"action": "extract"}, True),
            ("git_tool", {"action": "status"}, False),
            ("git_tool", {}, False),
            ("git_tool", {"action": "branch"}, False),
            ("git_tool", {"action": "branch", "branch": "feature"}, True),
            ("data_tool", {"action": "chart"}, False),
            ("data_tool", {"action": "chart", "output": "chart.svg"}, True),
            ("data_tool", {"action": "report"}, True),
            ("document_tool", {"action": "read"}, False),
            ("document_tool", {"action": "convert"}, True),
            ("media_tool", {"action": "probe"}, False),
            ("media_tool", {"action": "video_analyze"}, False),
            ("media_tool", {"action": "ocr"}, False),
            ("media_tool", {"action": "compare_screenshots"}, False),
            ("media_tool", {"action": "image_generate"}, True),
            ("media_tool", {"action": "convert"}, True),
            ("browser_control", {"action": "type_text"}, True),
            ("agent_mesh_tool", {"action": "roles"}, False),
            ("agent_mesh_tool", {"action": "parallel"}, True),
            ("model_tool", {"action": "history"}, False),
            ("model_tool", {"action": "rate_limit"}, True),
            ("e2e_tool", {"action": "list"}, False),
            ("e2e_tool", {"action": "check"}, False),
            ("cicd_tool", {"action": "inspect"}, False),
            ("cicd_tool", {"action": "template"}, True),
            ("watch_tool", {"action": "history"}, False),
            ("watch_tool", {"action": "check"}, True),
            ("delegate_task", {"role": "explore"}, False),
            ("delegate_task", {"role": "coding"}, True),
        ]
        for name, args, expected in cases:
            with self.subTest(name=name, args=args):
                self.assertEqual(is_mutating_call(name, args), expected)

    def test_read_counts_clear_only_after_a_mutating_action(self):
        from agent import _refresh_read_counts_after_tool

        counts = {"file.py": 2}
        _refresh_read_counts_after_tool(counts, "project_control", {"action": "list"})
        self.assertEqual(counts, {"file.py": 2})
        _refresh_read_counts_after_tool(
            counts, "project_control", {"action": "knowledge_add"},
        )
        self.assertEqual(counts, {})

    def test_no_duplicate_verify_exe_schema_or_func(self):
        self.assertEqual(
            sum(1 for s in TOOL_SCHEMAS if s["function"]["name"] == "verify_exe"), 1
        )
        # TOOL_FUNCS ist ein Dict; Duplicate Keys sind dort nicht sichtbar.

    def test_ui_action_marker_roundtrip(self):
        text = ui_result("open_panel", {"panel": "browser"}, "Panel browser geoeffnet.")
        clean, action = take_ui_action(text)
        self.assertEqual(action["action"], "open_panel")
        self.assertEqual(action["args"]["panel"], "browser")
        self.assertIn("Panel browser", clean)
        self.assertNotIn("__infliction_ui__", clean)

    def test_ui_action_carries_message_as_nutztext(self):
        """Runde 23: command_tool show/run legt den Text in ui_result(message)."""
        text = ui_result(
            "show_commands", {"name": "audit", "source": "skill"},
            " Geladener Skill-Inhalt ",
        )
        clean, action = take_ui_action(text)
        self.assertEqual(action["args"]["name"], "audit")
        self.assertEqual(action["args"]["message"], " Geladener Skill-Inhalt ")
        self.assertEqual(clean, " Geladener Skill-Inhalt ")
        self.assertNotIn("__infliction_ui__", clean)

    def test_take_ui_action_ignores_unknown(self):
        text = json.dumps({"__infliction_ui__": {"action": "delete_everything"}})
        clean, action = take_ui_action(text)
        self.assertEqual(action, None)
        self.assertEqual(clean, text)

    def test_take_ui_action_tolerates_plain_text(self):
        clean, action = take_ui_action("einfach antworten")
        self.assertEqual(clean, "einfach antworten")
        self.assertIsNone(action)


class UiControlToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        (Path(self.temp.name) / "app.py").write_text("print('x')\n", encoding="utf-8")
        self.ws = Workspace(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _run(self, **args):
        ok, result = run_tool(self.ws, "ui_control", args)
        self.assertTrue(ok, result)
        _, action = take_ui_action(result)
        return action

    def test_open_panel(self):
        action = self._run(action="open_panel", panel="browser")
        self.assertEqual(action["action"], "open_panel")
        self.assertEqual(action["args"]["panel"], "browser")

    def test_open_panel_supports_all_renderer_panels(self):
        from tools import UI_PANELS

        for panel in ("agents", "checkpoints", "memory", "mcp", "plan"):
            self.assertIn(panel, UI_PANELS)
            action = self._run(action="open_panel", panel=panel)
            self.assertEqual(action["args"]["panel"], panel)

    def test_inspect_actions_are_emittable(self):
        for action in ("show_diff", "show_preview", "show_web", "show_shortcuts"):
            emitted = self._run(action=action, text="geänderter Inhalt")
            self.assertEqual(emitted["action"], action)
            self.assertEqual(emitted["args"]["text"], "geänderter Inhalt")

    def test_open_panel_rejects_unknown(self):
        ok, result = run_tool(self.ws, "ui_control", {"action": "open_panel", "panel": "evil"})
        self.assertFalse(ok)
        self.assertIn("Unbekanntes Panel", result)

    def test_unknown_ui_action_directs_process_execution_to_execution_tools(self):
        ok, result = run_tool(self.ws, "ui_control", {"action": "run_script"})
        self.assertFalse(ok)
        self.assertIn("shell_tool", result)
        self.assertIn("process_tool", result)

    def test_open_file_with_line(self):
        action = self._run(action="open_file", path="app.py", line=3)
        self.assertEqual(action["args"], {"path": "app.py", "line": 3})

    def test_open_file_with_line_and_column(self):
        action = self._run(action="open_file", path="app.py", line=3, column=9)
        self.assertEqual(action["args"], {"path": "app.py", "line": 3, "column": 9})

    def test_open_file_outside_workspace_blocked(self):
        ok, result = run_tool(self.ws, "ui_control", {
            "action": "open_file", "path": "../secret.txt",
        })
        self.assertFalse(ok)

    def test_grep_search(self):
        action = self._run(action="grep_search", pattern="print", glob="*.py")
        self.assertEqual(action["args"]["pattern"], "print")
        self.assertEqual(action["args"]["glob"], "*.py")

    def test_self_review_action_uses_only_existing_files(self):
        action = self._run(action="trigger_self_review", files=["app.py", "missing.py"])
        self.assertEqual(action["args"]["files"], ["app.py"])

    def test_set_status_escapes_by_limiting_length(self):
        action = self._run(action="set_status", text="<img src=x>" * 100)
        self.assertLessEqual(len(action["args"]["text"]), 300)

    def test_lab_panel_never_opens_session(self):
        action = self._run(action="lab_panel", pid=123, process_name="fixture")
        self.assertEqual(action["action"], "lab_panel")
        self.assertEqual(action["args"]["pid"], 123)
        self.assertNotIn("token", json.dumps(action))


class ProjectControlToolTests(unittest.TestCase):
    def setUp(self):
        from projects import ProjectStore

        self.temp = tempfile.TemporaryDirectory()
        self._patch = patch("projects._migrate_legacy")
        self._patch.start()
        self.store = ProjectStore(MemoryVault(), Path(self.temp.name) / "data")
        self.ws = Workspace(self.temp.name)
        self.context = ToolContext(projects=self.store, project_id=None)

    def tearDown(self):
        self._patch.stop()
        self.temp.cleanup()

    def test_list_without_projects(self):
        ok, result = run_tool(
            self.ws, "project_control", {"action": "list"}, context=self.context,
        )
        self.assertTrue(ok)
        self.assertIn("Keine Projekte", result)

    def test_long_project_list_is_preserved_instead_of_sliced_inside_handler(self):
        rows = [
            {"id": f"project-{index:03d}", "name": f"Project {index:03d} " + ("x" * 40)}
            for index in range(30)
        ]
        self.store.list = lambda: rows

        with patch("tools.MAX_TOOL_RESULT", 200):
            ok, raw = run_tool(
                self.ws, "project_control", {"action": "list"}, context=self.context,
            )

        self.assertTrue(ok, raw)
        result = json.loads(raw)
        self.assertTrue(result["truncated"])
        artifact = result["output_artifact"]
        full_text = (Path(self.temp.name) / artifact["path"]).read_text(encoding="utf-8")
        self.assertIn("project-029 | Project 029", full_text)

    def test_create_switch_rename_delete(self):
        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "create", "name": "Test", "workspace": self.temp.name},
            context=self.context,
        )
        self.assertTrue(ok, result)
        _, created = take_ui_action(result)
        pid = created["args"]["project_id"]
        self.assertIsNotNone(self.store.get(pid))

        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "switch", "project_id": pid}, context=self.context,
        )
        self.assertTrue(ok)
        _, switched = take_ui_action(result)
        self.assertEqual(switched["args"]["project_id"], pid)

        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "rename", "project_id": pid, "name": "Neu"}, context=self.context,
        )
        self.assertTrue(ok, result)
        self.assertEqual(self.store.get(pid)["name"], "Neu")

        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "delete", "project_id": pid}, context=self.context,
        )
        self.assertTrue(ok, result)
        self.assertIsNone(self.store.get(pid))

    def test_knowledge_actions_store_and_recall_project_notes(self):
        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "create", "name": "Wissen", "workspace": self.temp.name},
            context=self.context,
        )
        self.assertTrue(ok, result)
        _, created = take_ui_action(result)
        pid = created["args"]["project_id"]
        self.store.set_active(pid)

        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "knowledge_add", "title": "Notiz",
             "content": "BLUE_HARBOR flag ist true", "source": "manuell"},
            context=self.context,
        )
        self.assertTrue(ok, result)
        _, added = take_ui_action(result)
        self.assertEqual(added["action"], "show_project_knowledge")

        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "knowledge_search", "project_id": pid, "query": "BLUE_HARBOR"},
            context=self.context,
        )
        self.assertTrue(ok, result)
        self.assertIn("Notiz", result)
        _, found = take_ui_action(result)
        self.assertEqual(found["args"]["query"], "BLUE_HARBOR")

    def test_knowledge_search_explains_when_a_match_is_from_old_source_version(self):
        project = self.store.create("Versioned", self.temp.name)
        pid = project["id"]
        self.store.set_active(pid)
        self.store.add_knowledge(
            pid, title="Release notes", url="https://example.org/history",
            content="Legacy retrieval marker was supported", source="web_fetch",
        )
        self.store.add_knowledge(
            pid, title="Release notes", url="https://example.org/history",
            content="Current release removes the old marker", source="web_fetch",
        )

        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "knowledge_search", "project_id": pid,
             "query": "legacy retrieval marker"}, context=self.context,
        )

        self.assertTrue(ok, result)
        self.assertIn("Fruehere Quellenversion", result)
        self.assertIn("Legacy retrieval marker was supported", result)
        self.assertIn("SHA-256 bestaetigt", result)

    def test_knowledge_list_reports_corrupted_body_without_exposing_it(self):
        project = self.store.create("Versioned", self.temp.name)
        pid = project["id"]
        damaged = self.store.get(pid)
        damaged["knowledge"] = [{
            "title": "Tampered", "url": "https://example.org/tampered",
            "source": "web_fetch", "content": "secret modified body",
            "content_sha256": "0" * 64, "versions": [],
        }]
        self.store._write(self.store._file(pid), damaged)

        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "knowledge_list", "project_id": pid}, context=self.context,
        )

        self.assertTrue(ok, result)
        self.assertIn("SHA-256 FEHLER", result)
        self.assertNotIn("secret modified body", result)

    def test_knowledge_list_explains_verified_but_truncated_excerpt(self):
        project = self.store.create("Long source", self.temp.name)
        pid = project["id"]
        self.store.add_knowledge(
            pid, title="Long", url="https://example.org/long-list",
            content="verified " * 100, source="web_fetch",
        )

        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "knowledge_list", "project_id": pid}, context=self.context,
        )

        self.assertTrue(ok, result)
        self.assertIn("SHA-256 bestaetigt; Auszug gekuerzt", result)

    def test_knowledge_graph_tool_stores_and_recalls_sourced_typed_graph(self):
        source = [{"kind": "file", "ref": "src/core.py:12"}]
        ok, result = run_tool(
            self.ws, "knowledge_graph_tool",
            {"action": "upsert_entity", "entity_id": "module-core",
             "entity_type": "module", "name": "Core", "sources": source},
            context=self.context,
        )
        self.assertTrue(ok, result)
        ok, result = run_tool(
            self.ws, "knowledge_graph_tool",
            {"action": "upsert_entity", "entity_id": "api",
             "entity_type": "service", "name": "API", "sources": source},
            context=self.context,
        )
        self.assertTrue(ok, result)
        ok, result = run_tool(
            self.ws, "knowledge_graph_tool",
            {"action": "upsert_relation", "relation_id": "core-owns-api",
             "source_id": "module-core", "relation_type": "owns",
             "target_id": "api", "sources": source},
            context=self.context,
        )
        self.assertTrue(ok, result)
        ok, result = run_tool(
            self.ws, "knowledge_graph_tool", {"action": "search", "query": "owns"},
            context=self.context,
        )
        self.assertTrue(ok, result)
        self.assertIn("core-owns-api", result)
        self.assertIn("src/core.py:12", result)

    def test_knowledge_graph_tool_traverses_active_edges_from_a_text_seed(self):
        for entity_id, name in (("module-api", "API module"), ("service-auth", "Auth service")):
            ok, result = run_tool(
                self.ws, "knowledge_graph_tool",
                {"action": "upsert_entity", "entity_id": entity_id,
                 "entity_type": "service", "name": name,
                 "sources": [{"kind": "file", "ref": f"src/{entity_id}.py"}]},
                context=self.context,
            )
            self.assertTrue(ok, result)
        ok, result = run_tool(
            self.ws, "knowledge_graph_tool",
            {"action": "upsert_relation", "relation_id": "api-auth",
             "source_id": "module-api", "relation_type": "calls",
             "target_id": "service-auth",
             "sources": [{"kind": "file", "ref": "src/api.py:24"}]},
            context=self.context,
        )
        self.assertTrue(ok, result)

        ok, result = run_tool(
            self.ws, "knowledge_graph_tool",
            {"action": "traverse", "query": "API module", "direction": "out", "depth": 1},
            context=self.context,
        )

        self.assertTrue(ok, result)
        payload = json.loads(result)
        self.assertEqual([row["id"] for row in payload["entities"]], ["module-api", "service-auth"])
        self.assertEqual(payload["relations"][0]["id"], "api-auth")
        self.assertEqual(payload["relations"][0]["sources"][0]["ref"], "src/api.py:24")

    def test_knowledge_graph_traversal_output_stays_valid_under_tool_budget(self):
        for index in range(30):
            ok, result = run_tool(
                self.ws, "knowledge_graph_tool",
                {"action": "upsert_entity", "entity_id": f"component-{index}",
                 "entity_type": "component", "name": f"Shared Query Component {index}",
                 "description": "x" * 7000,
                 "sources": [{"kind": "file", "ref": f"src/component-{index}.py"}]},
                context=self.context,
            )
            self.assertTrue(ok, result)

        ok, result = run_tool(
            self.ws, "knowledge_graph_tool",
            {"action": "traverse", "query": "Shared Query", "limit": 100},
            context=self.context,
        )

        self.assertTrue(ok, result)
        self.assertLessEqual(len(result), 9000)
        payload = json.loads(result)
        self.assertTrue(payload["output_truncated"])
        self.assertGreater(payload["omitted_entities"], 0)

    def test_knowledge_graph_tool_invalidates_evidence_and_keeps_audit_record(self):
        ok, result = run_tool(
            self.ws, "knowledge_graph_tool",
            {"action": "upsert_entity", "entity_id": "api",
             "entity_type": "service", "name": "API",
             "sources": [{"kind": "file", "ref": "src/api.py", "version": "v1"}]},
            context=self.context,
        )
        self.assertTrue(ok, result)

        ok, result = run_tool(
            self.ws, "knowledge_graph_tool",
            {"action": "invalidate_source", "entity_id": "api",
             "source_ref": "src/api.py", "source_version": "v1",
             "reason": "The analyzed revision is obsolete."},
            context=self.context,
        )
        self.assertTrue(ok, result)
        self.assertIn("invalidiert", result)

        ok, active = run_tool(
            self.ws, "knowledge_graph_tool", {"action": "search", "query": "API"},
            context=self.context,
        )
        self.assertTrue(ok, active)
        self.assertIn("keine passenden Treffer", active)

        ok, archived = run_tool(
            self.ws, "knowledge_graph_tool", {"action": "read"}, context=self.context,
        )
        self.assertTrue(ok, archived)
        self.assertIn("The analyzed revision is obsolete.", archived)

    def test_error_history_lists_classified_errors_and_persists_assessments(self):
        project = self.store.create("Error history", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"], run_id="current")
        self.store.append_run_event(project["id"], {
            "run_id": "failed-run", "task_id": "task-1", "step_id": "tool-1",
            "event": "tool_finished", "tool_name": "read_json", "status": "failed",
            "ok": False, "output_preview": "JSON path '$' is not an array",
        })

        ok, result = run_tool(
            self.ws, "error_history_tool", {"action": "search", "category": "data_format"},
            context=context,
        )
        self.assertTrue(ok, result)
        self.assertIn('"cause_status": "unassessed"', result)
        self.assertIn('"python"', result)

        ok, result = run_tool(
            self.ws, "error_history_tool",
            {"action": "assess", "run_id": "failed-run", "step_id": "tool-1",
             "cause_status": "hypothesis", "root_cause": "JSON root was assumed to be a list",
             "reproduction": "Call read_json at '$' on a JSON object", "confidence": 0.7},
            context=context,
        )
        self.assertTrue(ok, result)
        ok, result = run_tool(
            self.ws, "error_history_tool",
            {"action": "get", "run_id": "failed-run", "step_id": "tool-1"},
            context=context,
        )
        self.assertTrue(ok, result)
        self.assertIn('"cause_status": "hypothesis"', result)
        self.assertIn("JSON root was assumed", result)
        ok, result = run_tool(
            self.ws, "error_history_tool",
            {"action": "assess", "run_id": "failed-run", "step_id": "tool-1",
             "cause_status": "confirmed", "root_cause": "The JSON root is an object",
             "reproduction": "Call read_json with '$' on the object result",
             "confidence": 0.95},
            context=context,
        )
        self.assertFalse(ok)
        self.assertIn("exakt", result)
        ok, result = run_tool(
            self.ws, "error_history_tool",
            {"action": "assess", "run_id": "failed-run", "step_id": "tool-1",
             "cause_status": "confirmed", "root_cause": "The JSON root is an object",
             "reproduction": "Call read_json with '$' on the object result",
             "evidence": "JSON path '$' is not an array", "confidence": 0.95},
            context=context,
        )
        self.assertTrue(ok, result)
        ok, result = run_tool(
            self.ws, "error_history_tool",
            {"action": "get", "run_id": "failed-run", "step_id": "tool-1"},
            context=context,
        )
        self.assertTrue(ok, result)
        self.assertIn('"cause_status": "confirmed"', result)
        self.assertIn('"evidence": "JSON path', result)

    def test_solution_history_requires_logged_passing_tests_and_tracks_file_freshness(self):
        project = self.store.create("Solution history", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"], run_id="current")
        (Path(self.temp.name) / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        self.store.append_run_event(project["id"], {
            "run_id": "verified-run", "step_id": "test-step", "event": "tool_started",
            "tool_name": "run_tests", "arguments": '{"path":"tests"}',
        })
        self.store.append_run_event(project["id"], {
            "run_id": "verified-run", "step_id": "test-step", "event": "tool_finished",
            "tool_name": "run_tests", "status": "completed", "ok": True,
            "output_preview": "TESTS BESTANDEN\\nRan 3 tests",
        })
        args = {"action": "record", "run_id": "verified-run", "title": "Parser fix",
                "summary": "Reject malformed JSON.", "valid_for": "Current schema version.",
                "file_refs": ["app.py"]}

        ok, result = run_tool(self.ws, "solution_history_tool", args, context=context)
        self.assertTrue(ok, result)
        self.assertIn("gespeichert", result)
        ok, result = run_tool(
            self.ws, "solution_history_tool", {"action": "search", "query": "Parser"},
            context=context,
        )
        self.assertTrue(ok, result)
        self.assertIn('"freshness": "current"', result)
        (Path(self.temp.name) / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        ok, result = run_tool(
            self.ws, "solution_history_tool", {"action": "search", "query": "Parser"},
            context=context,
        )
        self.assertTrue(ok, result)
        self.assertIn('"freshness": "stale"', result)

    def test_active_project_cannot_be_deleted(self):
        project = self.store.create("Aktiv", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        ok, result = run_tool(
            self.ws, "project_control",
            {"action": "delete", "project_id": project["id"]}, context=context,
        )
        self.assertFalse(ok)
        self.assertIn("aktive Projekt", result)

    def test_without_store_fails_closed(self):
        ok, result = run_tool(
            self.ws, "project_control", {"action": "list"},
        )
        self.assertFalse(ok)
        self.assertIn("nicht verfuegbar", result)

    def test_run_log_tool_reads_only_the_latest_project_run_and_filters_events(self):
        project = self.store.create("Logs", self.temp.name)
        context = ToolContext(
            projects=self.store, project_id=project["id"], run_id="inspecting-run",
        )
        self.store.append_run_event(project["id"], {
            "run_id": "old-run", "event": "run_finished",
            "status": "failed", "text": "OLD_MARKER",
        })
        self.store.append_run_event(project["id"], {
            "run_id": "latest-run", "event": "agent_model_call",
            "text": "timeout while reading logs",
        })
        self.store.append_run_event(project["id"], {
            "run_id": "latest-run", "event": "tool_result",
            "tool_name": "read_file", "output_preview": "LOG_MARKER",
        })
        self.store.append_run_event(project["id"], {
            "run_id": "latest-run", "event": "model_call_metrics",
            "prompt_eval_count": 120, "prompt_cached_tokens": 88,
        })
        self.store.append_run_event(project["id"], {
            "run_id": "latest-run", "event": "run_finished", "status": "failed",
        })
        self.store.append_run_event(project["id"], {
            "run_id": "inspecting-run", "event": "run_started", "status": "running",
        })
        self.store.append_run_event(project["id"], {
            "run_id": "inspecting-run", "event": "model_call_metrics",
            "text": "CURRENT_RUN_MARKER",
        })

        ok, result = run_tool(
            self.ws, "run_log_tool", {"query": "LOG_MARKER"}, context=context,
        )

        self.assertTrue(ok, result)
        self.assertIn("latest-run", result)
        self.assertIn("read_file", result)
        self.assertNotIn("OLD_MARKER", result)
        self.assertNotIn("CURRENT_RUN_MARKER", result)
        self.assertNotIn("timeout while reading logs", result)

        ok, metrics_result = run_tool(
            self.ws, "run_log_tool", {}, context=context,
        )
        self.assertTrue(ok, metrics_result)
        self.assertIn('"prompt_cached_tokens": 88', metrics_result)

    def test_run_log_tool_requires_a_selected_project_store(self):
        ok, result = run_tool(self.ws, "run_log_tool", {})

        self.assertFalse(ok)
        self.assertIn("Projekt-Run-Log", result)

    def test_run_log_tool_measures_tool_accuracy_against_explicit_reference(self):
        project = self.store.create("Tool accuracy", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        self.store.append_run_event(project["id"], {
            "run_id": "accuracy-run", "event": "tool_started",
            "step_id": "step-1", "tool_name": "read_file",
            "arguments": '{"path":"src/main.py"}',
        })
        self.store.append_run_event(project["id"], {
            "run_id": "accuracy-run", "event": "tool_finished",
            "step_id": "step-1", "tool_name": "read_file", "ok": True,
        })
        self.store.append_run_event(project["id"], {
            "run_id": "accuracy-run", "event": "tool_started",
            "step_id": "step-2", "tool_name": "run_tests",
            "arguments": '{"path":"tests"}',
        })
        self.store.append_run_event(project["id"], {
            "run_id": "accuracy-run", "event": "tool_finished",
            "step_id": "step-2", "tool_name": "run_tests", "ok": False,
        })

        ok, raw = run_tool(self.ws, "run_log_tool", {
            "action": "tool_accuracy", "run_id": "accuracy-run",
            "expected_calls": (
                '[{"tool":"read_file","arguments":{"path":"src/main.py"}},'
                '{"tool":"run_tests","arguments":{"path":"tests"}},'
                '{"tool":"write_file","arguments":{"path":"result.md"}}]'
            ),
        }, context=context)

        self.assertTrue(ok, raw)
        report = json.loads(raw)
        self.assertEqual(report["reference_calls"], 3)
        self.assertEqual(report["observed_calls"], 2)
        self.assertEqual(report["tool_match_count"], 2)
        self.assertEqual(report["argument_match_count"], 2)
        self.assertEqual(report["successful_result_count"], 1)
        self.assertEqual(report["failed_result_count"], 1)
        self.assertEqual(report["missing_reference_calls"], 1)
        self.assertEqual(report["tool_accuracy_percent"], 66.67)

    def test_run_log_tool_accuracy_requires_a_reference_and_matching_run(self):
        project = self.store.create("Tool accuracy", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        ok, result = run_tool(self.ws, "run_log_tool", {
            "action": "tool_accuracy", "run_id": "missing-run",
            "expected_calls": '[]',
        }, context=context)
        self.assertFalse(ok)
        self.assertIn("keine passenden", result)

        ok, result = run_tool(self.ws, "run_log_tool", {
            "action": "tool_accuracy", "run_id": "missing-run",
        }, context=context)
        self.assertFalse(ok)
        self.assertIn("expected_calls", result)

    def test_run_log_tool_accuracy_aligns_extra_calls_without_cascading_mismatches(self):
        project = self.store.create("Tool sequence", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        for index, (name, args) in enumerate((
            ("read_file", '{"path":"a.py"}'),
            ("grep", '{"query":"TODO"}'),
            ("run_tests", '{"path":"tests"}'),
        ), 1):
            step_id = f"step-{index}"
            self.store.append_run_event(project["id"], {
                "run_id": "sequence-run", "event": "tool_started",
                "step_id": step_id, "tool_name": name, "arguments": args,
            })
            self.store.append_run_event(project["id"], {
                "run_id": "sequence-run", "event": "tool_finished",
                "step_id": step_id, "tool_name": name, "ok": True,
            })

        ok, raw = run_tool(self.ws, "run_log_tool", {
            "action": "tool_accuracy", "run_id": "sequence-run",
            "expected_calls": (
                '[{"tool":"read_file","arguments":{"path":"a.py"}},'
                '{"tool":"run_tests","arguments":{"path":"tests"}}]'
            ),
        }, context=context)

        self.assertTrue(ok, raw)
        report = json.loads(raw)
        self.assertEqual(report["exact_match_count"], 2)
        self.assertEqual(report["missing_reference_calls"], 0)
        self.assertEqual(report["extra_observed_calls"], 1)
        self.assertEqual(report["tool_accuracy_percent"], 66.67)

    def test_run_log_tool_schema_exposes_reference_accuracy_action(self):
        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "run_log_tool"
        )
        parameters = schema["parameters"]["properties"]
        self.assertIn("tool_accuracy", parameters["action"]["enum"])
        self.assertIn("build_success", parameters["action"]["enum"])
        self.assertIn("test_success", parameters["action"]["enum"])
        self.assertIn("expected_calls", parameters)
        self.assertIn("Referenzaufrufe", schema["description"])
        self.assertIn("run_id='all'", schema["description"])

    def test_run_log_tool_rejects_unknown_action_even_without_log_events(self):
        project = self.store.create("Empty logs", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        ok, result = run_tool(self.ws, "run_log_tool", {"action": "typo"}, context=context)
        self.assertFalse(ok)
        self.assertIn("action muss read, tool_accuracy, build_success oder test_success sein", result)

    def test_run_log_tool_reports_build_exit_and_artifact_evidence_separately(self):
        project = self.store.create("Build metrics", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        cases = (
            ("step-1", "build_exe", {"entrypoint": "app.py"}, True,
             "EXE erstellt: dist/app.exe\nPyInstaller completed"),
            ("step-2", "build_exe", {"entrypoint": "broken.py"}, False,
             "EXE-Build fehlgeschlagen (Exit 1); Datei nicht erzeugt."),
            ("step-3", "run_project_check", {"system": "npm", "action": "build"}, True,
             "PROJECT CHECK PASSED: npm build"),
            ("step-4", "run_project_check", {"system": "npm", "action": "test"}, True,
             "PROJECT CHECK PASSED: npm test"),
        )
        for step_id, tool, arguments, ok, output in cases:
            self.store.append_run_event(project["id"], {
                "run_id": "build-run", "event": "tool_started",
                "step_id": step_id, "tool_name": tool,
                "arguments": json.dumps(arguments),
            })
            self.store.append_run_event(project["id"], {
                "run_id": "build-run", "event": "tool_finished",
                "step_id": step_id, "tool_name": tool, "ok": ok,
                "output_preview": output,
            })

        ok, raw = run_tool(self.ws, "run_log_tool", {
            "action": "build_success", "run_id": "build-run",
        }, context=context)

        self.assertTrue(ok, raw)
        report = json.loads(raw)
        self.assertEqual(report["build_attempts"], 3)
        self.assertEqual(report["exit_success_count"], 2)
        self.assertEqual(report["failed_count"], 1)
        self.assertEqual(report["artifact_confirmed_count"], 1)
        self.assertEqual(report["artifact_unverified_count"], 1)
        self.assertEqual(report["build_success_percent"], 66.67)
        self.assertEqual(report["excluded_non_build_checks"], 1)

    def test_run_log_tool_confirms_project_build_artifacts_from_inventory_summary(self):
        project = self.store.create("Artifact build metrics", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        self.store.append_run_event(project["id"], {
            "run_id": "artifact-run", "event": "tool_started",
            "step_id": "build-1", "tool_name": "run_project_check",
            "arguments": json.dumps({"system": "maven", "action": "build"}),
        })
        self.store.append_run_event(project["id"], {
            "run_id": "artifact-run", "event": "tool_finished",
            "step_id": "build-1", "tool_name": "run_project_check", "ok": True,
            "output_preview": (
                'PROJECT CHECK PASSED: maven build\n'
                'BUILD_ARTIFACTS_SUMMARY: '
                '{"status":"complete","artifact_count":2,'
                '"sample_paths":["target/app.jar"]}'
            ),
        })

        ok, raw = run_tool(self.ws, "run_log_tool", {
            "action": "build_success", "run_id": "artifact-run",
        }, context=context)

        self.assertTrue(ok, raw)
        report = json.loads(raw)
        self.assertEqual(report["artifact_confirmed_count"], 1)
        self.assertEqual(report["artifact_unverified_count"], 0)
        self.assertEqual(report["builds"][0]["artifact"], "target/app.jar")

    def test_run_log_tool_treats_malformed_artifact_summary_as_unverified(self):
        project = self.store.create("Malformed artifact summary", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        self.store.append_run_event(project["id"], {
            "run_id": "malformed-artifact-run", "event": "tool_started",
            "step_id": "build-1", "tool_name": "run_project_check",
            "arguments": json.dumps({"system": "cmake", "action": "build"}),
        })
        self.store.append_run_event(project["id"], {
            "run_id": "malformed-artifact-run", "event": "tool_finished",
            "step_id": "build-1", "tool_name": "run_project_check", "ok": True,
            "output_preview": (
                'PROJECT CHECK PASSED: cmake build\n'
                'BUILD_ARTIFACTS_SUMMARY: {"artifact_count":"many"}'
            ),
        })

        ok, raw = run_tool(self.ws, "run_log_tool", {
            "action": "build_success", "run_id": "malformed-artifact-run",
        }, context=context)

        self.assertTrue(ok, raw)
        report = json.loads(raw)
        self.assertEqual(report["artifact_confirmed_count"], 0)
        self.assertEqual(report["artifact_unverified_count"], 1)

    def test_run_log_tool_aggregates_test_outcomes_and_explicit_case_counts(self):
        project = self.store.create("Test metrics", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        cases = (
            ("step-1", "run_tests", {"path": "tests"}, True,
             {"test_total": 5, "test_passed": 3, "test_failed": 0,
              "test_skipped": 2, "test_summary_format": "unittest"}),
            ("step-2", "run_project_check", {"system": "npm", "action": "test"}, False,
             {"test_total": 4, "test_passed": 2, "test_failed": 1,
              "test_skipped": 1, "test_summary_format": "node_tap"}),
            ("step-3", "run_project_check", {"system": "npm", "action": "build"}, True, {}),
        )
        for step_id, tool, arguments, ok, metrics in cases:
            self.store.append_run_event(project["id"], {
                "run_id": "test-run", "event": "tool_started",
                "step_id": step_id, "tool_name": tool,
                "arguments": json.dumps(arguments),
            })
            self.store.append_run_event(project["id"], {
                "run_id": "test-run", "event": "tool_finished",
                "step_id": step_id, "tool_name": tool, "ok": ok,
                **metrics,
            })

        ok, raw = run_tool(self.ws, "run_log_tool", {
            "action": "test_success", "run_id": "test-run",
        }, context=context)

        self.assertTrue(ok, raw)
        report = json.loads(raw)
        self.assertEqual(report["test_attempts"], 2)
        self.assertEqual(report["runner_success_count"], 1)
        self.assertEqual(report["runner_failed_count"], 1)
        self.assertEqual(report["case_summary_runs"], 2)
        self.assertEqual(report["test_total"], 9)
        self.assertEqual(report["test_passed"], 5)
        self.assertEqual(report["test_failed"], 1)
        self.assertEqual(report["test_skipped"], 3)
        self.assertEqual(report["excluded_non_test_checks"], 1)

    def test_run_log_tool_aggregates_test_history_without_colliding_step_ids(self):
        project = self.store.create("Test history", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        for run_id, ok, metrics in (
            ("run-one", True, {
                "test_total": 4, "test_passed": 3, "test_failed": 0,
                "test_skipped": 0, "test_todo": 1,
                "test_summary_format": "jest",
            }),
            ("run-two", False, {
                "test_total": 3, "test_passed": 2, "test_failed": 1,
                "test_skipped": 0, "test_summary_format": "pytest",
            }),
        ):
            self.store.append_run_event(project["id"], {
                "run_id": run_id, "event": "tool_started", "step_id": "step-1",
                "tool_name": "run_project_check",
                "arguments": json.dumps({"system": "python", "action": "test"}),
            })
            self.store.append_run_event(project["id"], {
                "run_id": run_id, "event": "tool_finished", "step_id": "step-1",
                "tool_name": "run_project_check", "ok": ok, **metrics,
            })

        ok, raw = run_tool(self.ws, "run_log_tool", {
            "action": "test_success", "run_id": "all",
        }, context=context)

        self.assertTrue(ok, raw)
        report = json.loads(raw)
        self.assertEqual(report["run_count"], 2)
        self.assertEqual(report["test_attempts"], 2)
        self.assertEqual(report["runner_success_count"], 1)
        self.assertEqual(report["runner_failed_count"], 1)
        self.assertEqual(report["test_total"], 7)
        self.assertEqual(report["test_passed"], 5)
        self.assertEqual(report["test_failed"], 1)
        self.assertEqual(report["test_todo"], 1)
        self.assertEqual(report["runs"]["run-one"]["test_total"], 4)
        self.assertEqual(report["runs"]["run-one"]["test_todo"], 1)
        self.assertEqual(report["runs"]["run-two"]["test_total"], 3)

    def test_run_log_test_history_bounds_details_but_keeps_aggregate_counts(self):
        project = self.store.create("Bounded test history", self.temp.name)
        context = ToolContext(projects=self.store, project_id=project["id"])
        events = []
        for index in range(25):
            run_id = f"run-{index:02d}"
            events.extend((
                {"run_id": run_id, "event": "tool_started", "step_id": "same-step",
                 "tool_name": "run_tests", "arguments": json.dumps({"path": "tests"})},
                {"run_id": run_id, "event": "tool_finished", "step_id": "same-step",
                 "tool_name": "run_tests", "ok": True, "test_total": 1,
                 "test_passed": 1, "test_failed": 0, "test_skipped": 0},
            ))

        with patch.object(self.store, "get_run_events", return_value=events):
            ok, raw = run_tool(self.ws, "run_log_tool", {
                "action": "test_success", "run_id": "all",
            }, context=context)

        self.assertTrue(ok, raw)
        report = json.loads(raw)
        self.assertEqual(report["run_count"], 25)
        self.assertEqual(report["test_attempts"], 25)
        self.assertEqual(report["test_total"], 25)
        self.assertEqual(report["runs_omitted_from_detail"], 15)
        self.assertEqual(report["attempts_omitted_from_detail"], 15)
        self.assertEqual(len(report["runs"]), 10)
        self.assertEqual(len(report["summaries"]), 10)


class SelfReviewToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        (Path(self.temp.name) / "app.py").write_text(
            "def f():\n    return 1\n", encoding="utf-8",
        )
        self.ws = Workspace(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _client(self):
        async def fake_agent(**kwargs):
            return {"ok": True, "files": kwargs.get("files") or [], "findings": [],
                    "rejected": [], "counts": {"files": 1, "findings": 0, "rejected": 0}}
        return SimpleNamespace(agent=fake_agent)

    def test_target_project_uses_workspace(self):
        context = ToolContext(ollama=self._client(), model="test-model")
        ok, result = run_tool(
            self.ws, "self_review",
            {"target": "project", "files": ["app.py"]}, context=context,
        )
        self.assertTrue(ok, result)
        _, action = take_ui_action(result)
        self.assertEqual(action["action"], "show_self_review")
        self.assertFalse(action["args"]["own"])

    def test_own_target_defaults_are_checked(self):
        context = ToolContext(ollama=self._client(), model="test-model")
        ok, result = run_tool(self.ws, "self_review", {}, context=context)
        root = own_source_root()
        if root is None:
            self.assertFalse(ok)
            return
        self.assertTrue(ok, result)
        _, action = take_ui_action(result)
        self.assertTrue(action["args"]["own"])
        self.assertEqual(len(action["args"]["payload"]["files"]), 4)

    def test_missing_client_fails_closed(self):
        ok, result = run_tool(self.ws, "self_review", {"target": "project", "files": ["app.py"]})
        self.assertFalse(ok)
        self.assertIn("Modellclient", result)


class BrowserControlValidationTests(unittest.TestCase):
    def test_invalid_url_is_rejected_without_launch(self):
        from browser_control import BrowserError, _safe_url
        with self.assertRaises(BrowserError):
            _safe_url("file:///etc/passwd")
        self.assertEqual(_safe_url("https://example.com"), "https://example.com")

    def test_actions_are_whitelisted(self):
        from browser_control import BrowserControl
        browser = BrowserControl()
        with self.assertRaises(Exception):
            browser.act("eval", value="alert(1)")

    def test_screenshot_persists_cdp_image_under_workspace_state(self):
        from browser_control import BrowserControl

        with tempfile.TemporaryDirectory() as temp:
            browser = BrowserControl(ws_root=temp)
            with patch.object(browser, "connect"), patch.object(
                browser, "send", return_value={"data": "iVBORw0KGgo="},
            ) as send:
                result = browser.act("screenshot")

            send.assert_called_once_with("Page.captureScreenshot", {"format": "png"})
            shot = next((Path(temp) / ".infliction" / "browser").glob("shot-*.png"))
            self.assertEqual(shot.read_bytes(), b"\x89PNG\r\n\x1a\n")
            self.assertIn(str(shot), result)

    def test_screenshot_rejects_empty_cdp_capture(self):
        from browser_control import BrowserControl, BrowserError

        browser = BrowserControl()
        with patch.object(browser, "connect"), patch.object(browser, "send", return_value={}):
            with self.assertRaisesRegex(BrowserError, "Screenshot leer"):
                browser.act("screenshot")

    def test_screenshot_rejects_invalid_base64_or_non_png_data(self):
        from browser_control import BrowserControl, BrowserError

        browser = BrowserControl()
        for payload in ("%%%", "bm90LWEtcG5n"):
            with self.subTest(payload=payload), patch.object(browser, "connect"), patch.object(
                browser, "send", return_value={"data": payload}
            ):
                with self.assertRaisesRegex(BrowserError, "Screenshot-Daten"):
                    browser.act("screenshot")

    def test_click_dispatches_mouse_events_at_validated_target_coordinates(self):
        from browser_control import BrowserControl

        browser = BrowserControl()
        with patch.object(browser, "connect"), patch.object(
            browser, "js", return_value={"x": 42.5, "y": 18.0}
        ) as js, patch.object(browser, "send") as send:
            result = browser.act("click", selector="#save")

        self.assertIn("Mausklick", result)
        self.assertIn("getBoundingClientRect", js.call_args.args[0])
        self.assertIn("elementFromPoint", js.call_args.args[0])
        self.assertEqual(
            [call.args[0] for call in send.call_args_list],
            ["Input.dispatchMouseEvent"] * 3,
        )
        self.assertEqual(
            [call.args[1]["type"] for call in send.call_args_list],
            ["mouseMoved", "mousePressed", "mouseReleased"],
        )
        self.assertEqual(send.call_args_list[1].args[1]["x"], 42.5)
        self.assertEqual(send.call_args_list[2].args[1]["y"], 18.0)

    def test_click_scrolls_offscreen_target_into_view_before_hit_testing(self):
        from browser_control import BrowserControl

        browser = BrowserControl()
        with patch.object(browser, "connect"), patch.object(
            browser, "js", side_effect=[True, {"x": 80.0, "y": 40.0}]
        ) as js, patch.object(browser, "send") as send:
            browser.act("click", selector="#continue")

        self.assertEqual(js.call_count, 2)
        self.assertIn("scrollIntoView", js.call_args_list[0].args[0])
        self.assertIn("elementFromPoint", js.call_args_list[1].args[0])
        self.assertEqual(len(send.call_args_list), 3)

    def test_click_rejects_hidden_or_obscured_target_without_mouse_event(self):
        from browser_control import BrowserControl, BrowserError

        browser = BrowserControl()
        for state in (None, {"error": "blocked"}):
            with self.subTest(state=state), patch.object(browser, "connect"), patch.object(
                browser, "js", return_value=state
            ), patch.object(browser, "send") as send:
                with self.assertRaisesRegex(BrowserError, "sichtbar|verdeckt"):
                    browser.act("click", selector="#save")
                send.assert_not_called()

    def test_type_text_requires_matching_focused_input_and_uses_cdp(self):
        from browser_control import BrowserControl, BrowserError

        browser = BrowserControl()
        with patch.object(browser, "connect"), patch.object(
            browser, "js", return_value=True
        ) as js, patch.object(browser, "send") as send:
            result = browser.act("type_text", selector="#message", value="Hallo Welt")

        self.assertIn("Text eingegeben", result)
        self.assertIn("document.activeElement", js.call_args.args[0])
        send.assert_called_once_with("Input.insertText", {"text": "Hallo Welt"})

        with patch.object(browser, "connect"), patch.object(
            browser, "js", return_value=False
        ), patch.object(browser, "send") as send:
            with self.assertRaisesRegex(BrowserError, "fokussiert"):
                browser.act("type_text", selector="#other", value="Hallo")
            send.assert_not_called()

    def test_existing_logged_in_browser_is_attached(self):
        from browser_control import BrowserControl

        browser = BrowserControl()
        with patch.object(
            BrowserControl, "_probe_port", return_value="http://127.0.0.1:9222"
        ), patch.object(browser, "_http") as http, patch(
            "browser_control.httpx.get"
        ) as get:
            get.return_value.json.return_value = {"Browser": "Chrome/140"}
            http.return_value.json.return_value = [{"type": "page", "id": "p1"}]
            rows = browser.targets()
        self.assertEqual(rows[0]["id"], "p1")
        self.assertTrue(browser.external)
        self.assertEqual(browser.mode, "attached")

    def test_stop_keeps_the_users_browser_running(self):
        from browser_control import BrowserControl

        browser = BrowserControl()
        browser.external = True
        terminated = []
        browser.process = SimpleNamespace(
            poll=lambda: None,
            terminate=lambda: terminated.append(True),
        )
        browser.act("stop")
        self.assertEqual(terminated, [])

    def test_profile_clone_copies_only_authentication_files(self):
        from browser_control import BrowserControl

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "real"
            (source / "Default" / "Network").mkdir(parents=True)
            (source / "Local State").write_text("state", encoding="utf-8")
            (source / "Default" / "Network" / "Cookies").write_bytes(b"x")
            (source / "Default" / "History").write_text("history", encoding="utf-8")
            destination = BrowserControl._clone_profile(source, Path(temp) / "work")
            self.assertTrue((destination / "Local State").is_file())
            self.assertTrue((destination / "Default" / "Network" / "Cookies").is_file())
            self.assertFalse((destination / "Default" / "History").exists())

    def test_search_builds_an_encoded_query_url(self):
        from browser_control import BrowserControl

        browser = BrowserControl()

        def fake_js(expression: str) -> str:
            return "complete" if "readyState" in expression else "https://example.com"

        with patch.object(
            browser, "target", return_value={"id": "p1"}
        ), patch.object(browser, "connect"), patch.object(
            browser, "send"
        ) as send, patch.object(browser, "js", side_effect=fake_js), patch.object(
            browser, "_page_summary", return_value="ZUSAMMENFASSUNG"
        ):
            text = browser.act("search", value="site:unknowncheats.me Waveshield <script>")
        navigation = [
            call.args[1]["url"] for call in send.call_args_list
            if call.args and call.args[0] == "Page.navigate"
        ]
        self.assertEqual(len(navigation), 1)
        self.assertIn("q=site%3Aunknowncheats.me+Waveshield", navigation[0])
        self.assertNotIn("<script>", navigation[0])
        self.assertIn("ZUSAMMENFASSUNG", text)

    def test_read_posts_returns_numbered_posts(self):
        from browser_control import BrowserControl

        browser = BrowserControl()

        def fake_js(expression: str) -> Any:
            if "querySelectorAll" in expression and "posts" in expression:
                return {
                    "title": "Thread",
                    "url": "https://example.com/thread",
                    "posts": ["Post A", "Post B"],
                }
            return None

        with patch.object(browser, "connect"), patch.object(
            browser, "js", side_effect=fake_js
        ):
            text = browser.act("read_posts")
        self.assertIn("POSTS: 2", text)
        self.assertIn("--- POST 1 ---", text)
        self.assertIn("Post B", text)

    def test_forms_builds_unique_selectors_from_element_ancestry(self):
        from browser_control import BrowserControl

        browser = BrowserControl()
        with patch.object(browser, "connect"), patch.object(
            browser, "js", return_value=[]
        ) as js:
            browser.act("forms")

        expression = js.call_args.args[0]
        self.assertIn("parentElement.children", expression)
        self.assertIn("nth-of-type", expression)
        self.assertNotIn("(i + 1)", expression)

    def test_browser_schema_actions_match_controller_dispatch(self):
        import ast

        import tools

        schemas = tools.TOOL_SCHEMAS
        schema = next(
            item["function"]["parameters"]
            for item in schemas
            if item.get("function", {}).get("name") == "browser_control"
        )
        exposed = set(schema["properties"]["action"]["enum"])
        source_path = Path(__file__).parents[1] / "browser_control.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        action_method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "act"
        )
        handled = set()
        for node in ast.walk(action_method):
            if not isinstance(node, ast.Compare):
                continue
            if not isinstance(node.left, ast.Name) or node.left.id != "action":
                continue
            for operator, right in zip(node.ops, node.comparators):
                if isinstance(operator, ast.Eq) and isinstance(right, ast.Constant):
                    if isinstance(right.value, str):
                        handled.add(right.value)
                elif isinstance(operator, ast.In) and isinstance(
                    right, (ast.Set, ast.Tuple, ast.List)
                ):
                    handled.update(
                        item.value for item in right.elts
                        if isinstance(item, ast.Constant) and isinstance(item.value, str)
                    )

        self.assertEqual(exposed, handled)

    def test_snapshot_reports_accessibility_control_states(self):
        from browser_control import BrowserControl

        browser = BrowserControl()
        tree = {"nodes": [{
            "ignored": False,
            "role": {"value": "button"},
            "name": {"value": "Speichern"},
            "properties": [
                {"name": "disabled", "value": {"value": True}},
                {"name": "focused", "value": {"value": True}},
                {"name": "expanded", "value": {"value": False}},
            ],
        }]}
        with patch.object(browser, "connect"), patch.object(
            browser, "send", return_value=tree
        ):
            result = browser.act("snapshot")

        self.assertIn("button: Speichern", result)
        self.assertIn("disabled=true", result)
        self.assertIn("focused=true", result)
        self.assertIn("expanded=false", result)

    def test_next_page_url_mode_does_not_click(self):
        from browser_control import BrowserControl

        browser = BrowserControl()
        with patch.object(browser, "connect"), patch.object(
            browser, "js", return_value={
                "current": 1,
                "best": {
                    "href": "https://example.com/thread?page=2",
                    "text": "Weiter",
                },
            }
        ) as js:
            text = browser.act("next_page", value="url")
        self.assertIn("page=2", text)
        self.assertEqual(js.call_count, 1)


class UiActionEventTests(unittest.TestCase):
    def test_task_tracker_contract_blocks_run_tests_until_contradictions_are_fixed(self):
        import asyncio

        from agent import Agent

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(
                "def add_task(tasks, text):\n"
                "    task = {'id': 1, 'text': text, 'done': False}\n"
                "    tasks.append(task)\n"
                "    return task\n",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_task_tracker.py").write_text(
                "import unittest, task_tracker\n"
                "class TestAdd(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        tasks = []\n"
                "        task_tracker.add_task(tasks, 'x')\n"
                "        self.assertEqual(len(tasks), 0)\n",
                encoding="utf-8",
            )
            instance = Agent(None, Workspace(temp), "Build a task tracker CLI", reflections=False)
            instance.current_task = "Build a task tracker CLI"
            with patch("agent.run_tool") as execute:
                events = asyncio.run(_collect(instance, [
                    {"id": "tests", "name": "run_tests", "arguments": {"path": "."}},
                ]))

        execute.assert_not_called()
        results = [event for event in events if event.get("type") == "tool_result"]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["ok"])
        self.assertIn("TASK-TRACKER-VERTRAG BLOCKIERT", results[0]["preview"])
        self.assertIn("add_task muss genau einen Eintrag anhaengen", results[0]["preview"])

    def test_cancel_waits_for_active_mutation_and_skips_later_tool_calls(self):
        import asyncio
        import threading

        from agent import Agent

        async def scenario(root):
            agent = Agent(object(), Workspace(root), "test", reflections=False)
            started = threading.Event()
            release = threading.Event()
            calls = [
                {"id": "first", "name": "create_dir", "arguments": {"path": "first"}},
                {"id": "second", "name": "create_dir", "arguments": {"path": "second"}},
            ]

            async def fake_run(messages, _task, allow_reflect=True):
                agent._tool_batch_active.set()
                messages.append({"role": "assistant", "content": "", "tool_calls": [
                    {"id": call["id"], "function": {
                        "name": call["name"], "arguments": call["arguments"],
                    }} for call in calls
                ]})
                for call in calls:
                    yield {"type": "tool_start", "id": call["id"], "name": call["name"]}
                async for event in agent._exec_tools(messages, calls):
                    yield event
                agent._tool_batch_active.clear()
                yield {"type": "final", "text": "abgebrochen", "gaps": 1}

            agent._run = fake_run
            messages = [{"role": "user", "content": "create dirs"}]
            events = []

            def fake_tool(_workspace, _name, args, context=None):
                if args["path"] == "first":
                    started.set()
                    release.wait(5)
                return True, "created"

            async def consume():
                async for event in agent.run(messages, "create dirs"):
                    events.append(event)

            with patch("agent.run_tool", side_effect=fake_tool) as run_tool:
                consumer = asyncio.create_task(consume())
                started_ok = await asyncio.to_thread(started.wait, 3)
                self.assertTrue(started_ok, "first tool did not start")
                agent.request_cancel()
                release.set()
                await asyncio.wait_for(consumer, 5)

            return events, messages, run_tool.call_count

        with tempfile.TemporaryDirectory() as temp:
            events, messages, calls_made = asyncio.run(scenario(temp))

        self.assertEqual(calls_made, 1)
        tool_messages = [message for message in messages if message.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 2)
        self.assertEqual(tool_messages[0]["content"], "created")
        self.assertIn("nicht mehr gestartet", tool_messages[1]["content"])
        self.assertEqual(sum(event.get("type") == "final" for event in events), 1)

    def test_run_cancellation_stops_model_stream_and_returns_final_state(self):
        import asyncio

        from agent import Agent

        async def scenario(root):
            agent = Agent(object(), Workspace(root), "test", reflections=False)
            release = asyncio.Event()
            closed = asyncio.Event()

            async def fake_run(_messages, _task, allow_reflect=True):
                try:
                    yield {"type": "content", "text": "partial"}
                    await release.wait()
                    yield {"type": "final", "text": "should not continue", "gaps": 0}
                finally:
                    closed.set()

            agent._run = fake_run
            events = []
            async for event in agent.run([{"role": "user", "content": "hello"}], "hello"):
                events.append(event)
                if event.get("type") == "content":
                    agent.request_cancel()
            return events, closed.is_set()

        with tempfile.TemporaryDirectory() as temp:
            events, stream_closed = asyncio.run(scenario(temp))

        final = next(event for event in events if event.get("type") == "final")
        self.assertIn("abgebrochen", final["text"].casefold())
        self.assertEqual(events[-2]["type"], "done")
        self.assertEqual(events[-1]["type"], "messages")
        self.assertTrue(stream_closed)

    def test_cancelled_batch_records_skipped_tool_without_executing_it(self):
        import asyncio

        from agent import Agent

        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent.current_task = "hello"
            agent.request_cancel()
            messages = []
            with patch("agent.run_tool") as run_tool:
                events = asyncio.run(_collect(agent, [{
                    "id": "read-1", "name": "read_file",
                    "arguments": {"path": "app.py"},
                }], messages))

        run_tool.assert_not_called()
        self.assertEqual(events[-1]["type"], "tool_result")
        self.assertFalse(events[-1]["ok"])
        self.assertIn("nicht mehr gestartet", events[-1]["preview"])
        self.assertEqual(messages[-1]["role"], "tool")

    def test_context_tool_emits_ui_action_event(self):
        import asyncio

        from agent import Agent

        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)

            def fake_run(ws, name, args, context=None):
                from tools import ui_result
                return True, ui_result(
                    "open_panel", {"panel": "browser"}, "Panel browser geoeffnet."
                )

            with patch("agent.run_tool", side_effect=fake_run):
                events = asyncio.run(_collect(agent, [
                    {"id": "ui-1", "name": "ui_control",
                     "arguments": {"action": "open_panel", "panel": "browser"}},
                ]))

        ui_events = [e for e in events if e.get("type") == "ui_action"]
        self.assertEqual(len(ui_events), 1)
        self.assertEqual(ui_events[0]["action"], "open_panel")
        self.assertEqual(ui_events[0]["args"]["panel"], "browser")
        self.assertEqual(ui_events[0]["tool"], "ui_control")
        self.assertEqual(ui_events[0]["id"], "ui-1")
        tool_results = [e for e in events if e.get("type") == "tool_result"]
        self.assertNotIn("__infliction_ui__", tool_results[0]["preview"])
        self.assertIsInstance(tool_results[0]["ms"], int)
        self.assertGreaterEqual(tool_results[0]["ms"], 0)

    def test_blocked_hook_emits_ui_action(self):
        import asyncio

        from types import SimpleNamespace

        from agent import Agent

        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent._hooks = type("BlockingHooks", (), {
                "pre_tool_use": lambda self, name, args: SimpleNamespace(
                    allowed=False, reason="nicht erlaubt", context="",
                ),
            })()
            events = asyncio.run(_collect(agent, [
                {"id": "hook-1", "name": "write_file",
                 "arguments": {"path": "x.txt", "content": "a"}},
            ]))

        ui_events = [e for e in events if e.get("type") == "ui_action"]
        self.assertEqual(len(ui_events), 1)
        self.assertEqual(ui_events[0]["action"], "hook_blocked")
        self.assertEqual(ui_events[0]["id"], "hook-1")
        self.assertEqual(ui_events[0]["args"]["tool"], "write_file")

    def test_ordinary_tool_does_not_emit_ui_action(self):
        import asyncio

        from agent import Agent

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "app.py").write_text("x = 1\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            events = asyncio.run(_collect(agent, [
                {"id": "read-1", "name": "read_file", "arguments": {"path": "app.py"}},
            ]))
        self.assertFalse(any(e.get("type") == "ui_action" for e in events))

    def test_structured_tool_error_reaches_model_context_and_tool_event(self):
        import asyncio
        import json
        from unittest.mock import patch
        from agent import Agent

        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            messages = []
            error_output = json.dumps({
                "success": False, "error_code": "target_unavailable",
                "error": "No app is open", "retryable": False,
                "details": {"operation": "list_procedures"},
            })
            with patch("agent.run_tool", return_value=(False, error_output)):
                events = asyncio.run(_collect(agent, [{
                    "id": "error-1", "name": "read_file",
                    "arguments": {},
                }], messages=messages))

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertEqual(result["error"]["code"], "TARGET_UNAVAILABLE")
        self.assertIs(result["error"]["retryable"], False)
        self.assertIn("STRUCTURED TOOL ERROR", messages[-1]["content"])
        self.assertIn("TARGET_UNAVAILABLE", messages[-1]["content"])


async def _collect(agent, calls, messages=None):
    return [event async for event in agent._exec_tools(messages if messages is not None else [], calls)]


class OwnSourceRootTests(unittest.TestCase):
    def test_root_contains_server(self):
        root = own_source_root()
        if root is None:
            self.skipTest("eigener Quellcode nicht verfuegbar")
        self.assertTrue((root / "backend" / "server.py").is_file())


class OversizedToolOutputTests(unittest.TestCase):
    def test_context_tool_tuple_results_are_preserved_when_oversized(self):
        payload_text = json.dumps({"rows": ["x" * 12_000]})
        registration = SimpleNamespace(
            handler=lambda ws, context=None, **args: (True, payload_text),
        )

        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            with (
                patch("tools.TOOL_REGISTRY.get", return_value=registration),
                patch("tools.CONTEXT_TOOLS", frozenset({"synthetic_context_tool"})),
            ):
                ok, raw = run_tool(workspace, "synthetic_context_tool", {})

            self.assertTrue(ok, raw)
            result = json.loads(raw)
            self.assertTrue(result["truncated"])
            artifact = result["output_artifact"]
            stored = json.loads((Path(temp) / artifact["path"]).read_text(encoding="utf-8"))
            self.assertEqual(stored["rows"], ["x" * 12_000])

    def test_long_memory_consolidation_result_uses_shared_artifact_preservation(self):
        candidates = [
            {
                "similarity": 0.99, "possible_conflict": False, "conflicts": [],
                "left": {"date": "2026-11-30", "text": f"LEFT-{index} " + "l" * 480},
                "right": {"date": "2026-11-30", "text": f"RIGHT-{index} " + "r" * 480},
            }
            for index in range(8)
        ]
        preview = {
            "scanned_entries": 16, "total_entries": 16,
            "scan_complete": True, "candidates": candidates,
        }

        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            with (
                patch("project_memory.memory_consolidation_candidates", return_value=preview),
                patch("tools.MAX_TOOL_RESULT", 200),
            ):
                ok, raw = run_tool(workspace, "memory_tool", {
                    "action": "consolidation_candidates", "limit": 8,
                })

            self.assertTrue(ok, raw)
            result = json.loads(raw)
            self.assertTrue(result["truncated"])
            artifact = result["output_artifact"]
            full_text = (Path(temp) / artifact["path"]).read_text(encoding="utf-8")
            self.assertIn("RIGHT-7", full_text)

    def test_large_json_result_is_saved_and_can_be_read_in_chunks(self):
        payload_text = json.dumps({"rows": [{"code": "x" * 12_000}]})
        registration = SimpleNamespace(handler=lambda ws, **args: payload_text)

        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            with patch("tools.TOOL_REGISTRY.get", return_value=registration):
                ok, raw = run_tool(workspace, "synthetic_large_tool", {})

            self.assertTrue(ok, raw)
            result = json.loads(raw)
            artifact = result["output_artifact"]
            self.assertTrue(result["truncated"])
            self.assertEqual(artifact["format"], "json")
            self.assertEqual(artifact["sha256"], hashlib.sha256(
                payload_text.encode("utf-8"),
            ).hexdigest())

            chunks = []
            offset = 0
            while True:
                page = json.loads(workspace.read_file(
                    artifact["path"], char_offset=offset, char_limit=6_000,
                ))
                chunks.append(page["content"])
                if not page["more"]:
                    break
                offset = page["next_char_offset"]
            self.assertEqual("".join(chunks), payload_text)

    def test_unpreservable_tool_output_returns_explicit_incomplete_error(self):
        payload_text = json.dumps({"rows": ["x" * 300]})
        registration = SimpleNamespace(handler=lambda ws, **args: payload_text)

        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            with (
                patch("tools.TOOL_REGISTRY.get", return_value=registration),
                patch("tools.MAX_TOOL_RESULT", 100),
                patch("tools.MAX_TOOL_OUTPUT_ARTIFACT_BYTES", 100),
            ):
                ok, raw = run_tool(workspace, "synthetic_large_tool", {})

            self.assertFalse(ok)
            result = json.loads(raw)
            self.assertEqual(result["error_code"], "OUTPUT_PRESERVATION_FAILED")
            self.assertFalse(result["output_complete"])
            self.assertIn("kleinerer Seitengröße", result["remediation"])

    def test_oversized_output_redacts_secret_assignments_before_storage(self):
        payload_text = json.dumps({
            "api_key": "private-test-key",
            "code": "x" * 12_000,
        })
        registration = SimpleNamespace(handler=lambda ws, **args: payload_text)

        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            with patch("tools.TOOL_REGISTRY.get", return_value=registration):
                ok, raw = run_tool(workspace, "synthetic_large_tool", {})

            self.assertTrue(ok, raw)
            result = json.loads(raw)
            artifact = result["output_artifact"]
            self.assertTrue(artifact["redacted"])
            self.assertEqual(artifact["format"], "json")
            stored = (Path(temp) / artifact["path"]).read_text(encoding="utf-8")
            self.assertEqual(json.loads(stored)["api_key"], "[redacted]")
            self.assertNotIn("private-test-key", stored)
            self.assertIn("[redacted]", stored)
            self.assertNotIn("private-test-key", raw)


if __name__ == "__main__":
    unittest.main()
