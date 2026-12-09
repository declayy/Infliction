"""Tests fuer das Subagentsystem (Rollen, Tool-Filter, Summary)."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import Workspace


class RoleTests(unittest.TestCase):
    def test_delegate_schema_exposes_every_implemented_role(self):
        from subagents import role_names
        from tools import TOOL_SCHEMAS

        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "delegate_task"
        )
        role_schema = schema["parameters"]["properties"]["role"]
        self.assertEqual(role_schema["enum"], role_names())
        for role in role_names():
            self.assertIn(role, schema["description"])

    def test_all_roles_valid(self):
        from subagents import AGENT_ROLES, validate_role
        for name in AGENT_ROLES:
            self.assertEqual(validate_role(name.upper()), name)

    def test_unknown_role_rejected(self):
        from subagents import validate_role
        with self.assertRaises(ValueError):
            validate_role("ghost")

    def test_explore_and_plan_are_read_only(self):
        from subagents import is_read_only
        for name in ("explore", "plan", "review", "debug", "security"):
            self.assertTrue(is_read_only(name), name)
        self.assertFalse(is_read_only("general"))

    def test_specialized_roles_are_available(self):
        from subagents import AGENT_ROLES
        for name in ("coding", "debug", "testing", "docs", "security"):
            self.assertIn(name, AGENT_ROLES)
            self.assertTrue(AGENT_ROLES[name]["description"])

    def test_explore_cannot_write_or_delegate(self):
        from subagents import role_tools
        tools = role_tools("explore")
        self.assertIn("read_file", tools)
        self.assertNotIn("write_file", tools)
        self.assertNotIn("run_tests", tools)
        self.assertNotIn("delegate_task", tools)

    def test_general_gets_all_tools_except_delegate(self):
        from subagents import role_tools
        tools = role_tools("general")
        self.assertIn("read_file", tools)
        self.assertIn("write_file", tools)
        self.assertNotIn("delegate_task", tools)

    def test_general_prompt_does_not_make_all_rea_work_read_only(self):
        from subagents import _system_prompt
        prompt = _system_prompt("general", "Analysiere REA und verbessere den Code.")
        self.assertNotIn("REA bleibt read-only", prompt)
        self.assertIn("runtime_analyze", prompt)
        self.assertIn("Code- und Dateiaenderungen bleiben erlaubt", prompt)

    def test_no_role_can_delegate(self):
        from subagents import AGENT_ROLES, role_tools
        for name in AGENT_ROLES:
            self.assertNotIn("delegate_task", role_tools(name), name)

    def test_read_only_roles_get_an_action_filter(self):
        from subagents import read_only_actions
        debug = read_only_actions("debug")
        self.assertIsNotNone(debug)
        self.assertIn("process_tool", debug)
        self.assertIn("system_tool", debug)
        self.assertIn("list", debug["process_tool"])
        self.assertNotIn("start", debug["process_tool"])
        self.assertNotIn("env_set", debug["system_tool"])
        security = read_only_actions("security")
        self.assertIn("quality_tool", security)
        self.assertIn("secrets", security["quality_tool"])
        self.assertNotIn("format", security["quality_tool"])
        self.assertIsNone(read_only_actions("coding"))


class SummaryTests(unittest.TestCase):
    def test_mutation_summary_uses_action_not_tool_name(self):
        from subagents import _is_mutating_call

        self.assertFalse(_is_mutating_call("memory_tool", {"action": "search"}))
        self.assertTrue(_is_mutating_call("memory_tool", {"action": "replace"}))
        self.assertFalse(_is_mutating_call("project_control", {"action": "list"}))
        self.assertTrue(_is_mutating_call("project_control", {"action": "delete"}))

    def test_format_summary_is_compact(self):
        from subagents import format_summary
        text = format_summary({
            "role": "explore",
            "mutated": False,
            "tools_used": ["read_file", "grep"],
            "summary": "Datei X:12 enthaelt den Fehler.",
        })
        self.assertIn("[explore]", text)
        self.assertIn("Aenderungen: nein", text)
        self.assertIn("read_file, grep", text)
        self.assertIn("Datei X:12", text)


class IsolatedRunTests(unittest.TestCase):
    def test_run_subagent_uses_tool_filter_and_returns_summary(self):
        """Prueft den Lauf ohne echtes Modell via Fake-Agent."""
        from subagents import run_subagent

        captured = {}

        class FakeAgent:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            async def run(self, messages, task, persist=True):
                self.messages = messages
                yield {"type": "content", "text": "stream"}
                yield {"type": "tool_start", "name": "read_file"}
                yield {"type": "final", "text": "Zusammenfassung mit Datei:12."}

        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            with patch("agent.Agent", FakeAgent):
                result = asyncio.run(run_subagent(
                    role="explore",
                    task="Untersuche backend/agent.py",
                    ollama=object(),
                    workspace=ws,
                    model="test-model",
                ))

        self.assertEqual(result["role"], "explore")
        self.assertIn("Datei:12", result["summary"])
        self.assertNotIn("stream", result["summary"])
        self.assertEqual(result["tools_used"], ["read_file"])
        self.assertFalse(result["mutated"])
        self.assertIsNotNone(captured.get("tool_filter"))
        self.assertNotIn("write_file", captured["tool_filter"])
        self.assertFalse(captured.get("reflections"))

    def test_delegate_task_tool_requires_context(self):
        from tools import delegate_task_tool, run_tool
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            ok, text = run_tool(ws, "delegate_task", {"task": "x"})
            self.assertFalse(ok)
            self.assertIn("Ollama-Client", text)

    def test_delegate_task_returns_summary_event(self):
        import tools as tools_mod
        from tools import ToolContext, take_ui_action

        fake = {
            "role": "review", "summary": "Befund in x.py:9",
            "tools_used": ["read_file"], "mutated": False, "events": 4,
        }

        async def fake_run(**kwargs):
            return fake

        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            ctx = ToolContext(ollama=object(), model="m")
            with patch("subagents.run_subagent", new=fake_run):
                ok, text = tools_mod.delegate_task_tool(
                    ws, context=ctx, role="review", task="pruefe"
                )
            self.assertTrue(ok)
            self.assertIn("Befund in x.py:9", text)
            clean, action = take_ui_action(text)
            self.assertEqual(action["action"], "subagent_done")
            self.assertEqual(action["args"]["role"], "review")
            self.assertNotIn("__infliction_ui__", clean)


class MutatingActionGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_readonly_agent_blocks_mutating_actions_but_allows_reads(self):
        from agent import Agent
        from subagents import read_only_actions, role_tools

        class MutatingModel:
            def __init__(self):
                self.calls = 0

            async def stream_chat(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield {"kind": "tool", "id": "p1", "name": "process_tool",
                           "arguments": {"action": "start", "command": "python -V"}}
                    yield {"kind": "tool", "id": "s1", "name": "system_tool",
                           "arguments": {"action": "env_set", "name": "X", "value": "y"}}
                    yield {"kind": "tool", "id": "s2", "name": "system_tool",
                           "arguments": {"action": "info"}}
                    return
                yield {"kind": "content", "text": "Fertig."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(
                MutatingModel(), Workspace(Path(tmp)), "test",
                reflections=False, think=False,
                tool_filter=role_tools("debug"),
                readonly_actions=read_only_actions("debug"),
            )
            results = {}
            task = (
                "untersuche mal kurz die prozesse und systeminfos in diesem "
                "projekt und melde die befunde mit datei:zeile"
            )
            async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            ):
                if event.get("type") == "tool_result":
                    results[event.get("id")] = event

        self.assertIn("p1", results)
        self.assertIn("s1", results)
        self.assertIn("s2", results)
        self.assertFalse(results["p1"]["ok"])
        self.assertIn("Read-only-Rolle", results["p1"]["preview"])
        self.assertFalse(results["s1"]["ok"])
        self.assertIn("Read-only-Rolle", results["s1"]["preview"])
        self.assertTrue(results["s2"]["ok"], results["s2"]["preview"])

    def test_run_subagent_passes_the_action_filter_to_the_child(self):
        from subagents import run_subagent

        captured = {}

        class FakeAgent:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            async def run(self, messages, task, persist=True):
                yield {"type": "final", "text": " Nur gelesen."}

        with tempfile.TemporaryDirectory() as tmp:
            with patch("agent.Agent", FakeAgent):
                result = asyncio.run(run_subagent(
                    role="debug",
                    task="Diagnose ohne Eingriff",
                    ollama=object(),
                    workspace=Workspace(Path(tmp)),
                    model="test-model",
                ))

        self.assertFalse(result["mutated"])
        actions = captured.get("readonly_actions")
        self.assertIsNotNone(actions)
        self.assertIn("process_tool", actions)
        self.assertNotIn("start", actions["process_tool"])

    def test_successful_mutating_action_is_reported_as_a_change(self):
        from subagents import run_subagent

        class FakeAgent:
            def __init__(self, **kwargs):
                pass

            async def run(self, messages, task, persist=True):
                yield {"type": "tool_start", "id": "e1", "name": "system_tool",
                       "args": '{"action": "env_set", "name": "X", "value": "y"}'}
                yield {"type": "tool_result", "id": "e1", "name": "system_tool",
                       "ok": True}
                yield {"type": "final", "text": "Erledigt."}

        with tempfile.TemporaryDirectory() as tmp:
            with patch("agent.Agent", FakeAgent):
                result = asyncio.run(run_subagent(
                    role="general",
                    task="Setze X",
                    ollama=object(),
                    workspace=Workspace(Path(tmp)),
                    model="test-model",
                ))

        self.assertTrue(result["mutated"])

    def test_blocked_mutating_action_is_not_reported_as_a_change(self):
        from subagents import run_subagent

        class FakeAgent:
            def __init__(self, **kwargs):
                pass

            async def run(self, messages, task, persist=True):
                # tool_start wird vor allen Gates emittiert; ein blockierter
                # oder fehlgeschlagener Write darf nicht als Aenderung gelten
                # (Runde 21).
                yield {"type": "tool_start", "id": "e1", "name": "write_file",
                       "args": '{"path": "x.txt", "content": "y"}'}
                yield {"type": "tool_result", "id": "e1", "name": "write_file",
                       "ok": False}
                yield {"type": "final", "text": "Blockiert."}

        with tempfile.TemporaryDirectory() as tmp:
            with patch("agent.Agent", FakeAgent):
                result = asyncio.run(run_subagent(
                    role="general",
                    task="Schreibe x.txt",
                    ollama=object(),
                    workspace=Workspace(Path(tmp)),
                    model="test-model",
                ))

        self.assertFalse(result["mutated"])

    def test_announced_but_unfinished_write_is_not_reported_as_a_change(self):
        from subagents import run_subagent

        class FakeAgent:
            def __init__(self, **kwargs):
                pass

            async def run(self, messages, task, persist=True):
                yield {"type": "tool_start", "id": "e1", "name": "write_file",
                       "args": '{"path": "x.txt", "content": "y"}'}
                yield {"type": "final", "text": "Abgebrochen."}

        with tempfile.TemporaryDirectory() as tmp:
            with patch("agent.Agent", FakeAgent):
                result = asyncio.run(run_subagent(
                    role="general",
                    task="Schreibe x.txt",
                    ollama=object(),
                    workspace=Workspace(Path(tmp)),
                    model="test-model",
                ))

        self.assertFalse(result["mutated"])


if __name__ == "__main__":
    unittest.main()
