"""Regression: Testreparatur bei Tracebacks auf nicht existierende Module.

Der reale Ledger-Lauf nannte `core/triggerbot.py` und `core/wallhack.py`,
obwohl diese Dateien nicht existierten. Die Reparatur blockierte daraufhin
read_file fuer die echte Quelldatei und lies den Agenten im Kreis laufen.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import (  # noqa: E402
    Agent, _missing_import_repair_guidance, _test_failure_source_paths,
)
from tools import Workspace  # noqa: E402


def _workspace_with_missing_module(temp: str) -> Workspace:
    root = Path(temp)
    (root / "core").mkdir()
    (root / "core" / "__init__.py").write_text("", encoding="utf-8")
    (root / "core" / "esp.py").write_text(
        "def enable():\n    return True\n", encoding="utf-8",
    )
    (root / "tests").mkdir()
    (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
    return Workspace(root)


def _missing_module_messages(workspace: Workspace) -> list[dict]:
    return [
        {"role": "user", "content": "Fix the Rob Run cheat."},
        {"role": "tool", "name": "run_tests", "content": (
            "TESTS FEHLGESCHLAGEN (Exit 1)\n"
            'File "tests/test_esp.py", line 4, in <module>\n'
            "    from core.triggerbot import is_triggering\n"
            "ModuleNotFoundError: No module named 'core.triggerbot'\n"
        )},
    ]


class TestRepairLedgerRegression(unittest.IsolatedAsyncioTestCase):
    async def test_discord_tests_that_import_runtime_bot_are_blocked_before_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "bot.py").write_text(
                "import discord\nfrom discord.ext import commands\n"
                "from discord_logic import ping_response\n"
                "bot = commands.Bot(command_prefix='!')\n"
                "@bot.tree.command(name='ping')\n"
                "async def ping(interaction):\n"
                "    await interaction.response.send_message(ping_response())\n"
                "def run(): bot.run('token')\n"
                "if __name__ == '__main__': run()\n",
                encoding="utf-8",
            )
            (root / "discord_logic.py").write_text(
                "def ping_response(): return 'Pong!'\n", encoding="utf-8",
            )
            (root / "requirements.txt").write_text("discord.py\n", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_bot.py").write_text(
                "import unittest\nimport bot\n"
                "from discord_logic import ping_response\n"
                "class Tests(unittest.TestCase):\n"
                "    def test_ping(self): self.assertEqual(ping_response(), 'Pong!')\n",
                encoding="utf-8",
            )
            task = "Create a Discord bot with a /ping slash command, write offline tests and run tests."
            agent = Agent(object(), Workspace(root), "test", reflections=False)
            agent.current_task = task
            with patch("agent.run_tool") as run_tool:
                events = [event async for event in agent._exec_tools(
                    [
                        {"role": "user", "content": task},
                        {"role": "tool", "name": "web_fetch", "content": (
                            "--- https://discordpy.readthedocs.io/en/stable/interactions/api.html "
                            "(120 Zeichen) ---\nThe CommandTree.command decorator registers a command."
                        )},
                    ],
                    [{"id": "run", "name": "run_tests", "arguments": {"path": "tests"}}],
                )]
                feedback = events[-1].get("content", events[-1].get("preview", ""))
                retry_messages = [
                    {"role": "user", "content": task},
                    {"role": "tool", "name": "web_fetch", "content": (
                        "--- https://discordpy.readthedocs.io/en/stable/interactions/api.html "
                        "(120 Zeichen) ---\nThe CommandTree.command decorator registers a command."
                    )},
                    {"role": "assistant", "tool_calls": [{
                        "id": "run", "function": {"name": "run_tests", "arguments": "{}"},
                    }]},
                    {"role": "tool", "tool_call_id": "run", "name": "run_tests",
                     "content": feedback},
                ]
                retry_events = [event async for event in agent._exec_tools(
                    retry_messages,
                    [{"id": "run-again", "name": "run_tests", "arguments": {"path": "tests"}}],
                )]

        self.assertFalse(events[-1].get("ok", True))
        self.assertIn("Offline-Tests", events[-1].get("content", events[-1].get("preview", "")))
        self.assertIn("TEST-REPARATUR ERFORDERLICH", str(retry_events[-1]))
        run_tool.assert_not_called()

    async def test_missing_discord_dependency_allows_extracted_logic_module(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            output = (
                "TESTS FEHLGESCHLAGEN (Exit 1)\n"
                "Traceback (most recent call last):\n"
                '  File "tests/test_bot.py", line 4, in <module>\n'
                f'  File "{workspace.root / "bot.py"}", line 5, in <module>\n'
                "ModuleNotFoundError: No module named 'discord'\n"
            )
            (workspace.root / "bot.py").write_text("import discord\n", encoding="utf-8")
            messages = [
                {"role": "user", "content": "Implement a Discord bot with tests."},
                {"role": "tool", "name": "run_tests", "content": output},
            ]
            agent = Agent(object(), workspace, "Discord bot", reflections=False)
            agent.current_task = "Discord bot"
            agent._test_recovery_active = True
            with patch("agent.run_tool", return_value=(True, "Erstellt: discord_logic.py")):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "logic", "name": "write_file",
                    "arguments": {"path": "discord_logic.py", "content": "def ping(): return 'pong'\n"},
                }])]

        self.assertTrue(events[-1].get("ok", True), events[-1])

    async def test_missing_discord_dependency_allows_bot_entrypoint_integration(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            output = (
                "TESTS FEHLGESCHLAGEN (Exit 1)\n"
                "Traceback (most recent call last):\n"
                '  File "tests/test_bot.py", line 4, in <module>\n'
                f'  File "{workspace.root / "bot.py"}", line 5, in <module>\n'
                "ModuleNotFoundError: No module named 'discord'\n"
            )
            (workspace.root / "bot.py").write_text("import discord\n", encoding="utf-8")
            messages = [
                {"role": "user", "content": "Implement a Discord bot with tests."},
                {"role": "tool", "name": "run_tests", "content": output},
            ]
            agent = Agent(object(), workspace, "Discord bot", reflections=False)
            agent.current_task = "Discord bot"
            agent._test_recovery_active = True
            with patch("agent.run_tool", return_value=(True, "Aktualisiert: bot.py")):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "bot-integration", "name": "replace_in_file",
                    "arguments": {
                        "path": "bot.py", "old_text": "import discord",
                        "new_text": "from discord_logic import ping_response",
                    },
                }])]

        self.assertTrue(events[-1].get("ok", True), events[-1])

    async def test_missing_discord_dependency_does_not_allow_arbitrary_new_file(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            output = (
                "TESTS FEHLGESCHLAGEN (Exit 1)\n"
                "Traceback (most recent call last):\n"
                '  File "tests/test_bot.py", line 4, in <module>\n'
                f'  File "{workspace.root / "bot.py"}", line 5, in <module>\n'
                "ModuleNotFoundError: No module named 'discord'\n"
            )
            (workspace.root / "bot.py").write_text("import discord\n", encoding="utf-8")
            messages = [
                {"role": "user", "content": "Implement a Discord bot with tests."},
                {"role": "tool", "name": "run_tests", "content": output},
            ]
            agent = Agent(object(), workspace, "Discord bot", reflections=False)
            agent.current_task = "Discord bot"
            agent._test_recovery_active = True
            with patch("agent.run_tool", return_value=(True, "unexpected")):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "random", "name": "write_file",
                    "arguments": {"path": "unrelated.py", "content": "x = 1\n"},
                }])]

        self.assertFalse(events[-1].get("ok", True), events[-1])
        self.assertIn("Test-Reparatur auf Quellcode beschraenkt", events[-1]["preview"])

    async def test_dependency_manifest_remains_allowed_after_followup_test_error(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            first_failure = (
                "ModuleNotFoundError: No module named 'discord'\n"
                f'File "{workspace.root / "bot.py"}", line 5, in <module>\n'
            )
            latest_failure = (
                "NameError: name 'unittest' is not defined\n"
                'File "tests/test_bot.py", line 13, in <module>\n'
            )
            messages = [
                {"role": "user", "content": "Implement a Discord bot with tests."},
                {"role": "tool", "name": "run_tests", "content": first_failure},
                {"role": "assistant", "content": "repair"},
                {"role": "tool", "name": "run_tests", "content": latest_failure},
            ]
            agent = Agent(object(), workspace, "Discord bot", reflections=False)
            agent.current_task = "Discord bot"
            agent._test_recovery_active = True
            with patch("agent.run_tool", return_value=(True, "Erstellt: requirements.txt")):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "requirements", "name": "write_file",
                    "arguments": {"path": "requirements.txt", "content": "discord.py\n"},
                }])]

        self.assertTrue(events[-1].get("ok", True), events[-1])

    def test_missing_unittest_import_gets_direct_recovery_guidance(self):
        guidance = _missing_import_repair_guidance(
            "NameError: name 'unittest' is not defined", "Discord bot",
        )
        self.assertIn("am Dateianfang", guidance)
        self.assertIn("__main__", guidance)

    def test_missing_module_is_not_locked_in_as_repair_target(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            output = _missing_module_messages(workspace)[1]["content"]
            self.assertEqual(_test_failure_source_paths(output, workspace), [])

    async def test_real_source_stays_readable_when_traceback_names_missing_module(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            messages = _missing_module_messages(workspace)
            agent = Agent(object(), workspace, "test", reflections=False)
            agent._test_recovery_active = True
            with patch("agent.run_tool", side_effect=lambda ws, name, args: (
                    True, ws.read_file(args["path"]) if name == "read_file"
                    else "unexpected")):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "esp", "name": "read_file",
                    "arguments": {"path": "core/esp.py"},
                }])]
            self.assertTrue(events[-1].get("ok", True), events[-1])
            self.assertIn("def enable()", events[-1]["preview"])

    async def test_missing_module_can_be_created_without_path_lock(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            messages = _missing_module_messages(workspace)
            agent = Agent(object(), workspace, "test", reflections=False)
            agent._test_recovery_active = True
            with patch("agent.run_tool", return_value=(True, "Erstellt: core/triggerbot.py")):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "create", "name": "write_file",
                    "arguments": {
                        "path": "core/triggerbot.py",
                        "content": "def is_triggering():\n    return False\n",
                    },
                }])]
            self.assertTrue(events[-1].get("ok", True), events[-1])

    async def test_newly_created_test_file_can_be_repaired_after_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            output = (
                "TESTS FEHLGESCHLAGEN (Exit 1)\n"
                "Traceback (most recent call last):\n"
                '  File "tests/test_esp.py", line 9, in test_enable\n'
                f'  File "{workspace.root / "core" / "esp.py"}", line 2, in enable\n'
                "AssertionError: expected False"
            )
            messages = [
                {"role": "user", "content": "Implement the requested application and verify it."},
                {"role": "tool", "name": "run_tests", "content": output},
                {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "create-test",
                    "function": {"name": "write_file", "arguments": {
                        "path": "tests/test_esp.py", "content": "test source",
                    }},
                }]},
                {"role": "tool", "tool_call_id": "create-test", "name": "write_file",
                 "content": "Erstellt: tests/test_esp.py"},
            ]
            agent = Agent(object(), workspace, "test", reflections=False)
            agent._test_recovery_active = True
            test_path = workspace.root / "tests" / "test_esp.py"
            test_path.write_text(
                "import unittest\nclass EspTests(unittest.TestCase):\n"
                "    def test_enable(self):\n        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            with patch("agent.run_tool", return_value=(True, "Ersetzt.")):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "edit-generated-test", "name": "replace_in_file",
                    "arguments": {
                        "path": "tests/test_esp.py",
                        "old_text": "self.assertTrue(True)",
                        "new_text": "self.assertTrue(bool(True))",
                    },
                }])]

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"], result.get("preview"))

    async def test_run_tests_is_blocked_when_new_test_replaces_the_method_it_claims_to_test(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            source = (
                "import unittest\n"
                "class Library:\n"
                "    def search(self, query): return []\n"
                "class TestLibrary(unittest.TestCase):\n"
                "    def test_search(self):\n"
                "        library = Library()\n"
                "        library.search = lambda query: ['fake']\n"
                "        self.assertEqual(library.search('term'), ['fake'])\n"
            )
            (workspace.root / "tests" / "test_search.py").write_text(source, encoding="utf-8")
            messages = [
                {"role": "user", "content": "Implement search and test it."},
                {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "new-test",
                    "function": {"name": "write_file", "arguments": {
                        "path": "tests/test_search.py", "content": source,
                    }},
                }]},
                {"role": "tool", "tool_call_id": "new-test", "name": "write_file",
                 "content": "Erstellt: tests/test_search.py"},
            ]
            instance = Agent(object(), workspace, "test", reflections=False)
            with patch("agent.run_tool", return_value=(True, "TESTS BESTANDEN")) as run_tool:
                events = [event async for event in instance._exec_tools(messages, [{
                    "id": "run", "name": "run_tests", "arguments": {"path": "tests"},
                }])]

            result = next(event for event in events if event.get("type") == "tool_result")
            self.assertFalse(result["ok"])
            self.assertIn("TEST-QUALITÄT BLOCKIERT", result["preview"])
            self.assertIn("tests/test_search.py", result["preview"])
            run_tool.assert_not_called()

            fixed_source = source.replace(
                "        library.search = lambda query: ['fake']\n"
                "        self.assertEqual(library.search('term'), ['fake'])\n",
                "        self.assertEqual(library.search('term'), [])\n",
            )
            (workspace.root / "tests" / "test_search.py").write_text(fixed_source, encoding="utf-8")
            messages.extend([
                {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "fix-test",
                    "function": {"name": "replace_in_file", "arguments": {
                        "path": "tests/test_search.py", "old_text": "fake test", "new_text": "real test",
                    }},
                }]},
                {"role": "tool", "tool_call_id": "fix-test", "name": "replace_in_file",
                 "content": "Ersetzt 1 Vorkommen in tests/test_search.py."},
            ])
            with patch("agent.run_tool", return_value=(True, "TESTS BESTANDEN")) as run_tool:
                retry_events = [event async for event in instance._exec_tools(messages, [{
                    "id": "retry-run", "name": "run_tests", "arguments": {"path": "tests"},
                }])]
            retry_result = next(event for event in retry_events if event.get("type") == "tool_result")
            self.assertTrue(retry_result["ok"], retry_result.get("preview"))
            run_tool.assert_called_once()

    async def test_run_tests_gate_also_checks_existing_test_files_changed_this_run(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            source = (
                "import unittest\n"
                "class Library:\n"
                "    def search(self, query): return []\n"
                "class TestLibrary(unittest.TestCase):\n"
                "    def test_search(self):\n"
                "        library = Library()\n"
                "        library.search = lambda query: ['fake']\n"
                "        self.assertEqual(library.search('term'), ['fake'])\n"
            )
            (workspace.root / "tests" / "test_search.py").write_text(source, encoding="utf-8")
            messages = [
                {"role": "user", "content": "Fix the search test."},
                {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "edit-test",
                    "function": {"name": "replace_in_file", "arguments": {
                        "path": "tests/test_search.py",
                        "old_text": "test_search", "new_text": "test_search",
                    }},
                }]},
                {"role": "tool", "tool_call_id": "edit-test", "name": "replace_in_file",
                 "content": "Ersetzt 1 Vorkommen in tests/test_search.py."},
            ]
            instance = Agent(object(), workspace, "test", reflections=False)
            with patch("agent.run_tool", return_value=(True, "TESTS BESTANDEN")) as run_tool:
                events = [event async for event in instance._exec_tools(messages, [{
                    "id": "run", "name": "run_tests", "arguments": {"path": "tests"},
                }])]

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertFalse(result["ok"])
        self.assertIn("tests/test_search.py", result["preview"])
        run_tool.assert_not_called()

    async def test_existing_test_file_stays_protected_during_source_repair(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            test_path = workspace.root / "tests" / "test_esp.py"
            test_path.write_text(
                "import unittest\nclass EspTests(unittest.TestCase):\n"
                "    def test_enable(self):\n        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            output = (
                "TESTS FEHLGESCHLAGEN (Exit 1)\n"
                "Traceback (most recent call last):\n"
                '  File "tests/test_esp.py", line 4, in test_enable\n'
                f'  File "{workspace.root / "core" / "esp.py"}", line 2, in enable\n'
                "AssertionError: expected False"
            )
            agent = Agent(object(), workspace, "test", reflections=False)
            agent._test_recovery_active = True
            with patch("agent.run_tool", return_value=(True, "Ersetzt.")):
                events = [event async for event in agent._exec_tools([
                    {"role": "user", "content": "Fix the requested application."},
                    {"role": "tool", "name": "run_tests", "content": output},
                ], [{
                    "id": "edit-existing-test", "name": "replace_in_file",
                    "arguments": {
                        "path": "tests/test_esp.py",
                        "old_text": "self.assertTrue(True)",
                        "new_text": "self.assertTrue(bool(True))",
                    },
                }])]

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertFalse(result["ok"])
        self.assertIn("Test-Reparatur auf Quellcode beschraenkt", result["preview"])

    async def test_generated_test_edit_allows_retry_when_traceback_still_names_product(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            output = (
                "TESTS FEHLGESCHLAGEN (Exit 1)\n"
                "Traceback (most recent call last):\n"
                '  File "tests/test_esp.py", line 4, in test_enable\n'
                f'  File "{workspace.root / "core" / "esp.py"}", line 2, in enable\n'
                "AssertionError: expected False"
            )
            agent = Agent(object(), workspace, "test", reflections=False)
            agent._test_recovery_active = True
            test_path = workspace.root / "tests" / "test_esp.py"
            test_path.write_text(
                "import unittest\nclass EspTests(unittest.TestCase):\n"
                "    def test_enable(self):\n        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            messages = [
                {"role": "user", "content": "Implement the requested application and verify it."},
                {"role": "tool", "name": "run_tests", "content": output},
                {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "create-generated-test",
                    "function": {"name": "write_file", "arguments": {
                        "path": "tests/test_esp.py", "content": "test source",
                    }},
                }]},
                {"role": "tool", "tool_call_id": "create-generated-test",
                 "name": "write_file", "content": "Erstellt: tests/test_esp.py"},
                {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "edit-generated-test",
                    "function": {"name": "replace_in_file", "arguments": {
                        "path": "tests/test_esp.py",
                        "old_text": "self.assertTrue(True)",
                        "new_text": "self.assertTrue(False)",
                    }},
                }]},
                {"role": "tool", "tool_call_id": "edit-generated-test",
                 "name": "replace_in_file", "content": "Ersetzt."},
            ]
            with patch("agent.run_tool", return_value=(True, "TESTS BESTANDEN")):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "retry-tests", "name": "run_tests", "arguments": {"path": "tests"},
                }])]

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"], result.get("preview"))

    async def test_existing_product_source_is_still_the_only_mutation_target(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = _workspace_with_missing_module(temp)
            output = (
                "TESTS FEHLGESCHLAGEN (Exit 1)\n"
                "Traceback (most recent call last):\n"
                '  File "tests/test_esp.py", line 9, in test_enable\n'
                f'  File "{workspace.root / "core" / "esp.py"}", line 2, in enable\n'
                "AssertionError: expected False"
            )
            messages = [
                {"role": "user", "content": "Fix core/esp.py."},
                {"role": "tool", "name": "run_tests", "content": output},
            ]
            self.assertEqual(
                _test_failure_source_paths(output, workspace), ["core/esp.py"],
            )
            agent = Agent(object(), workspace, "test", reflections=False)
            agent._test_recovery_active = True
            with patch("agent.run_tool", return_value=(True, "Erstellt: README.md")):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "wrong", "name": "write_file",
                    "arguments": {"path": "README.md", "content": "nope"},
                }])]
            self.assertFalse(events[-1].get("ok", True), events[-1])
            self.assertIn("Test-Reparatur auf Quellcode beschraenkt",
                          events[-1]["preview"])


if __name__ == "__main__":
    unittest.main()
