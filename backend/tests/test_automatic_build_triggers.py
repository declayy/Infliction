from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent as agent_module
from agent import Agent
from tools import Workspace, run_tool


class FixedModel:
    def __init__(self, tool_call=None):
        self.tool_call = tool_call
        self.calls = 0

    async def stream_chat(self, **_kwargs):
        self.calls += 1
        if self.tool_call is not None and self.calls == 1:
            yield self.tool_call
            return
        yield {"kind": "content", "text": "Fertig."}
        yield {"kind": "done", "message": {}, "tool_calls": []}


class AutomaticBuildTriggerTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, task: str, root: Path, model: FixedModel, *, plan_mode: bool = False):
        calls = []

        def fake_run_tool(workspace, name, arguments, context=None):
            if name == "run_project_check":
                calls.append((arguments["system"], arguments["action"]))
                return True, (
                    f"PROJECT CHECK PASSED: {arguments['system']} {arguments['action']}\n"
                    "test build succeeded"
                )
            return run_tool(workspace, name, arguments, context=context)

        agent = Agent(model, Workspace(root), "test", reflections=False)
        if plan_mode:
            agent._plan_state = SimpleNamespace(active=True)
        with patch.object(agent_module, "run_tool", side_effect=fake_run_tool):
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]
        return events, calls

    async def test_build_trigger_runs_after_successful_project_file_change(self):
        task = "Create a CMake project with a CMakeLists.txt file."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            model = FixedModel({
                "kind": "tool", "id": "write-cmake", "name": "write_file",
                "arguments": {
                    "path": "CMakeLists.txt",
                    "content": "cmake_minimum_required(VERSION 3.20)\nproject(sample C)\n",
                },
            })
            events, calls = await self._run(task, root, model)

        self.assertEqual(calls, [("cmake", "build")])
        starts = [event for event in events if event.get("type") == "tool_start"]
        self.assertEqual([event.get("name") for event in starts], ["write_file", "run_project_check"])
        self.assertTrue(any(event.get("type") == "tool_result" and event.get("name") == "run_project_check"
                            and event.get("ok") for event in events))

    async def test_explicit_build_runs_even_when_model_omits_tool_call(self):
        task = "Build the existing CMake project."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.20)\nproject(sample C)\n",
                encoding="utf-8",
            )
            events, calls = await self._run(task, root, FixedModel())

        self.assertEqual(calls, [("cmake", "build")])
        self.assertTrue(any(event.get("type") == "tool_result" and event.get("name") == "run_project_check"
                            and event.get("ok") for event in events))

    async def test_how_to_question_does_not_start_a_project_build(self):
        task = "How do I build this CMake project?"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.20)\nproject(sample C)\n",
                encoding="utf-8",
            )
            events, calls = await self._run(task, root, FixedModel())

        self.assertEqual(calls, [])
        self.assertFalse(any(event.get("type") == "tool_start"
                             and event.get("name") == "run_project_check" for event in events))

    async def test_automatic_build_obeys_plan_mode_and_does_not_retry_policy_block(self):
        task = "Build the existing CMake project."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.20)\nproject(sample C)\n",
                encoding="utf-8",
            )
            events, calls = await self._run(task, root, FixedModel(), plan_mode=True)

        self.assertEqual(calls, [])
        results = [event for event in events if event.get("type") == "tool_result"
                   and event.get("name") == "run_project_check"]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["ok"])
        self.assertIn("Planmodus aktiv", results[0]["preview"])

    def test_instruction_question_does_not_count_as_an_explicit_build_trigger(self):
        self.assertFalse(agent_module._explicit_project_check_request(
            "How do I build this CMake project?",
        ))
        self.assertTrue(agent_module._explicit_project_check_request(
            "Build this CMake project.",
        ))
        self.assertTrue(agent_module._explicit_project_check_request(
            "Could you check whether this project compiles?",
        ))


if __name__ == "__main__":
    unittest.main()
