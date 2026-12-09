"""Regressions für 'Analysiere das Projekt' ohne Dateinamen."""
import sys
import tempfile
import unittest
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import (
    Agent, _PLATFORM_TOOL_INTENTS, _has_ui_intent, _has_unfulfilled_read_announcement,
    _platform_tools_for_task,
    _actual_test_run_count, _blocked_test_preflight_in_batch,
    _is_test_run_policy_block, _recover_textual_tool_calls, _requires_test_run,
    _requires_web_research, _run_scoped_test_status,
)
from tools import Workspace


def _names(schemas: list[dict]) -> list[str]:
    return [str(schema.get("function", {}).get("name") or "") for schema in schemas]


class ProjectAnalysisToolsTests(unittest.TestCase):
    def test_agent_prompt_prescribes_compact_complete_symbol_pagination(self):
        from agent import SYSTEM_PROMPT

        self.assertIn('detail="compact"', SYSTEM_PROMPT)
        self.assertIn("demselben `snapshot`", SYSTEM_PROMPT)
        self.assertIn("bis `more=false`", SYSTEM_PROMPT)
        self.assertIn("dependency_resolution", SYSTEM_PROMPT)
        self.assertIn("next_package_offset", SYSTEM_PROMPT)
        self.assertIn("next_issue_offset", SYSTEM_PROMPT)
        self.assertIn("next_source_offset", SYSTEM_PROMPT)

    def test_module_mapping_requests_offer_code_index(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)

        for task in (
            "Map the modules and their public interfaces.",
            "Erfasse die Module und öffentlichen Schnittstellen.",
        ):
            with self.subTest(task=task):
                names = set(_names(agent._tools_for_task(task)))
                self.assertIn("code_index", names)

    def test_monorepo_tasks_offer_workspace_graph(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)

        names = set(_names(agent._tools_for_task(
            "Map monorepo workspace members, dependencies, and build order."
        )))

        self.assertIn("workspace_graph", names)

    def test_english_project_search_offers_content_search_tools(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)

        names = set(_names(agent._tools_for_task(
            "Search the project for every TODO."
        )))

        self.assertIn("grep", names)
        self.assertIn("read_file", names)
        self.assertIn("error_history_tool", names)

    def test_architecture_decision_requests_offer_decision_record_tool(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)

        names = set(_names(agent._tools_for_task(
            "Document this architecture decision with alternatives and consequences."
        )))

        self.assertIn("decision_record_tool", names)

    def test_knowledge_graph_requests_offer_graph_tool(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)

        names = set(_names(agent._tools_for_task(
            "Build a knowledge graph with entities, typed relationships, and sources."
        )))

        self.assertIn("knowledge_graph_tool", names)

    def test_graph_retrieval_requests_offer_knowledge_graph_tool(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)

        names = set(_names(agent._tools_for_task(
            "Use graph retrieval to trace dependencies from the API module."
        )))

        self.assertIn("knowledge_graph_tool", names)

    def test_vector_metadata_filter_requests_offer_vector_tool(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)

        names = set(_names(agent._tools_for_task(
            "Search the knowledge base with a metadata filter by Python language and file type."
        )))

        self.assertIn("vector_tool", names)

    def test_retrieval_evaluation_requests_offer_vector_tool(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)

        names = set(_names(agent._tools_for_task(
            "Evaluate retrieval recall and ranking against known relevant paths."
        )))

        self.assertIn("vector_tool", names)

    def test_error_history_requests_offer_diagnostic_tool(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)

        names = set(_names(agent._tools_for_task(
            "Search the error history and record reproduction conditions."
        )))

        self.assertIn("error_history_tool", names)

    def test_workspace_implementation_offers_solution_history_tool(self):
        from agent import _requires_file_change

        agent = Agent(None, Workspace("."), "test", reflections=False)
        task = "Implement this parser change and run the tests."

        names = set(_names(agent._tools_for_task(task)))

        self.assertTrue(_requires_file_change(task))
        self.assertIn("write_file", names)
        self.assertIn("run_tests", names)
        self.assertIn("solution_history_tool", names)

    def test_ocr_requests_route_to_the_media_tool(self):
        for task in (
            "Führe OCR auf diesem Screenshot aus.",
            "Lies den Text aus dem Bild aus.",
            "Erkenne die Schrift in diesem Bild.",
        ):
            with self.subTest(task=task):
                self.assertIn("media_tool", _platform_tools_for_task(task))

    def test_screenshot_comparison_requests_route_to_the_media_tool(self):
        for task in (
            "Vergleiche die beiden Screenshots mit Toleranz.",
            "Führe einen Pixelvergleich der Bilder aus.",
            "Prüfe diese UI-Änderung als visual regression.",
        ):
            with self.subTest(task=task):
                self.assertIn("media_tool", _platform_tools_for_task(task))

    def test_static_decompilation_with_explicit_save_target_offers_file_tools(self):
        from agent import _requires_file_change

        agent = Agent(None, Workspace("."), "test", reflections=False)
        task = (
            "Analysiere version.dll statisch, dekompiliere eine Funktion und "
            "speichere den Pseudocode in source.c."
        )

        names = set(_names(agent._tools_for_task(task)))

        self.assertTrue(_requires_file_change(task))
        self.assertIn("reverse_toolkit", names)
        self.assertIn("write_file", names)

    def test_followup_path_keeps_the_open_file_analysis_task(self):
        from agent import resolve_task

        original_task = (
            "Analysiere die Datei Wldp.dll und ermittle aus den vorhandenen Belegen "
            "ihre Struktur."
        )
        messages = [
            {"role": "user", "content": original_task},
            {"role": "assistant", "content": "Welche Datei meinst du genau?"},
            {"role": "user", "content": "Sie ist jetzt wieder drin."},
            {"role": "assistant", "content": "In welchem Ordner liegt sie?"},
            {"role": "user", "content": "Direkt im Jerry - Kopie Ordner."},
            {"role": "assistant", "content": "Wie lautet der genaue Pfad?"},
            {"role": "user", "content": r"E:\Jerry - Kopie\Wldp.dll"},
        ]

        resolved = resolve_task(messages, messages[-1]["content"])

        self.assertIn(original_task, resolved)
        self.assertIn(r"E:\Jerry - Kopie\Wldp.dll", resolved)
        self.assertIn("Setze den Auftrag fort", resolved)

    def test_preflight_blocks_are_not_counted_as_test_runs_or_test_failures(self):
        blocked = "TASK-TRACKER-VERTRAG BLOCKIERT: Fix before running tests."
        self.assertTrue(_is_test_run_policy_block(blocked))
        self.assertTrue(_is_test_run_policy_block("TEST-QUALITÄT BLOCKIERT: Fix test file."))
        messages = [
            {"role": "tool", "name": "run_tests", "content": blocked},
            {"role": "tool", "name": "run_tests", "content": "TESTS FEHLGESCHLAGEN (Exit 1)"},
        ]
        self.assertEqual(_actual_test_run_count(messages), 1)
        self.assertIsNone(Agent._last_test_status(messages[:1]))
        self.assertEqual(Agent._last_test_status(messages), "failed")

    def test_previous_chat_test_failure_is_not_current_run_evidence(self):
        old_failure = {"role": "tool", "name": "run_tests", "content": "TESTS FEHLGESCHLAGEN (Exit 1)"}
        current_run_prior_ids = {id(old_failure)}
        self.assertIsNone(_run_scoped_test_status([old_failure], current_run_prior_ids))
        agent = Agent(None, Workspace("."), "test", reflections=False)
        agent._run_prior_message_ids = current_run_prior_ids
        current_write = {
            "role": "assistant",
            "tool_calls": [{"id": "write-1", "function": {
                "name": "write_file", "arguments": {"path": "module.py"},
            }}],
        }
        messages = [old_failure, current_write]
        self.assertIsNone(agent._run_test_status(messages))
        self.assertEqual(agent._run_test_output(messages), "")
        warning = agent._python_test_warning(messages, {"module.py"})
        self.assertIn("run_tests wurde nicht ausgeführt", warning)
        self.assertNotIn("Tests sind fehlgeschlagen", warning)
        current_failure = {"role": "tool", "name": "run_tests", "content": "TESTS FEHLGESCHLAGEN (Exit 1)"}
        self.assertEqual(
            _run_scoped_test_status(
                [old_failure, current_failure], current_run_prior_ids,
            ),
            "failed",
        )

    def test_batch_detects_test_preflight_without_calling_it_a_test_failure(self):
        calls = [{"id": "test-1", "name": "run_tests"}]
        results = {"test-1": {"content": "TEST-QUALITÄT BLOCKIERT: Fix it first."}}
        self.assertTrue(_blocked_test_preflight_in_batch(calls, results))
        self.assertFalse(_blocked_test_preflight_in_batch(
            calls, {"test-1": {"content": "TESTS FEHLGESCHLAGEN (Exit 1)"}},
        ))

    def test_final_artifact_check_includes_task_tracker_contract(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(
                "def add_task(tasks, text):\n"
                "    task = {'text': text}\n"
                "    tasks.append(task)\n"
                "    return task\n",
                encoding="utf-8",
            )
            agent = Agent(None, Workspace(temp), "test", reflections=False)

            gaps = agent._collect_final_artifact_gaps(
                "Build a task tracker", set(), set(), [],
            )

        self.assertTrue(any("positive Ganzzahl-ID" in gap for gap in gaps), gaps)

    def test_cleanup_requirement_offers_delete_path_tool(self):
        agent = Agent(None, None, "test", reflections=False)
        task = (
            "Create a CLI project with tests. Ensure temporary test files are not left "
            "in the project workspace."
        )

        names = _names(agent._tools_for_task(task, include_test_runner=True))

        self.assertIn("delete_path", names)

    def test_python_source_filenames_do_not_trigger_external_api_research(self):
        task = (
            "Create task_tracker.py with add_task, list_tasks, mark_done, a safe import, "
            "CLI command behavior, and unittest coverage."
        )

        self.assertFalse(_requires_web_research(task))
        self.assertTrue(_requires_web_research(
            "Implement discord.py slash commands and check the current app_commands API."
        ))

    def test_binary_reconstruction_tools_do_not_imply_web_research(self):
        task = (
            "Dein Ziel ist die wldp.dll komplett zu rekonstruieren und komplett zu verstehen. "
            "Export-Tabelle mit Ghidra oder dnlib prüfen; das erklärt die öffentliche API. "
            "Funktionen mit ghidra_read lesen, "
            "Strings extrahieren und ein C- oder Python-Äquivalent schreiben."
        )

        self.assertFalse(_requires_web_research(task))
        self.assertTrue(_requires_web_research(
            "Recherchiere online die aktuelle offizielle Ghidra API-Dokumentation."
        ))

    def test_task_tracker_validator_rejects_silently_swallowed_corrupt_database(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(
                "import json\n"
                "def load_db(path):\n"
                "    try:\n"
                "        with open(path, encoding='utf-8') as f: return json.load(f)\n"
                "    except (OSError, json.JSONDecodeError): return []\n"
                "def add_task(tasks, text):\n"
                "    task = {'id': 1, 'text': text, 'done': False}\n"
                "    tasks.append(task)\n"
                "    return task\n"
                "def main():\n"
                "    try: tasks = load_tasks('tasks.json')\n"
                "    except ValueError as exc: print(exc)\n",
                encoding="utf-8",
            )
            agent = Agent(None, Workspace(temp), "test", reflections=False)

            gaps = agent._validate_task_tracker_contract("Build a task tracker CLI")

        self.assertTrue(any("beschädigte JSON-Datenbank" in gap for gap in gaps), gaps)

    def test_task_tracker_validator_rejects_module_launch_from_temp_cwd(self):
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
                "import subprocess, sys, tempfile, unittest\n"
                "class TestCLI(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        with tempfile.TemporaryDirectory() as tmp:\n"
                "            subprocess.run([sys.executable, '-m', 'task_tracker', 'add', 'x'], cwd=tmp)\n",
                encoding="utf-8",
            )
            agent = Agent(None, Workspace(temp), "test", reflections=False)

            gaps = agent._validate_task_tracker_contract("Build a task tracker CLI")

        self.assertTrue(any("-m task_tracker" in gap for gap in gaps), gaps)

    def test_task_tracker_validator_detects_inverted_done_display_and_missing_default(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(
                "def add_task(tasks, text):\n"
                "    task = {'id': 1, 'text': text}\n"
                "    tasks.append(task)\n"
                "    return task\n"
                "def list_tasks(tasks):\n"
                "    return '[ ]' if tasks[0]['done'] else '[x]'\n"
                "def mark_done(tasks, task_id):\n"
                "    tasks[0]['done'] = True\n"
                "    return tasks[0]\n",
                encoding="utf-8",
            )
            instance = Agent(None, Workspace(temp), "test", reflections=False)
            gaps = instance._validate_task_tracker_contract(
                "Build a task tracker. add_task creates a task with done=False; "
                "list_tasks returns a formatted string: '[ ]' for open and '[x]' for done tasks."
            )

        joined = "\n".join(gaps).casefold()
        self.assertIn("done=false", joined)
        self.assertIn("verkehrt", joined)

    def test_task_tracker_validator_rejects_test_asserting_add_task_does_not_append(self):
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
                "import unittest\n"
                "import task_tracker\n"
                "class TestAdd(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        tasks = []\n"
                "        task_tracker.add_task(tasks, 'x')\n"
                "        self.assertEqual(len(tasks), 0)\n",
                encoding="utf-8",
            )
            instance = Agent(None, Workspace(temp), "test", reflections=False)
            gaps = instance._validate_task_tracker_contract("Build a task tracker CLI")

        self.assertTrue(any("test_add" in gap and "anhaengen" in gap.casefold() for gap in gaps), gaps)

    def test_task_tracker_validator_suppresses_invalid_escape_warnings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(
                "def add_task(tasks, text):\n    tasks.append({'id': 1})\n"
                "    return tasks[-1]\n",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_task_tracker.py").write_text(r'''import unittest
class TestPath(unittest.TestCase):
    def test_path(self):
        value = "C:\Program Files"
''', encoding="utf-8")
            agent = Agent(None, Workspace(temp), "test", reflections=False)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", SyntaxWarning)
                agent._validate_task_tracker_contract("Build a task tracker")
                agent._validate_python_test_placement({"tests/test_task_tracker.py"})

        self.assertFalse(caught)

    def test_task_tracker_contract_catches_test_runner_and_database_mistakes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(
                "def load_tasks(): return [], True\n"
                "def add_task(tasks, text):\n"
                "    entry = {'id': 1, 'text': text, 'done': False}\n"
                "    tasks.append(entry)\n    return entry\n"
                "def list_tasks(tasks):\n    print(tasks)\n"
                "def main():\n"
                "    tasks, ok = load_tasks()\n"
                "    task = add_task(tasks, 'x')\n"
                "    tasks.append(task)\n"
                "    print(list_tasks(tasks))\n",
                encoding="utf-8",
            )
            (root / "tasks.json").write_text("[]", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            (tests / "test_task_tracker.py").write_text(
                "import subprocess, unittest\n"
                "class TestCLI(unittest.TestCase):\n"
                "    def run(self, args): return subprocess.run([str(self.script), *args])\n"
                "    def test_cli(self): pass\n",
                encoding="utf-8",
            )
            agent = Agent(None, Workspace(temp), "test", reflections=False)

            gaps = agent._validate_task_tracker_contract(
                "Baue einen task tracker. list_tasks gibt einen formatierten String "
                "zurueck. Teste den Standardpfad, Testdaten dürfen keine tasks.json im "
                "Projektordner zurücklassen."
            )

        combined = "\n".join(gaps).casefold()
        self.assertIn("rückgabewerte", combined)
        self.assertIn("testcase.run", combined)
        self.assertIn("sys.executable", combined)
        self.assertIn("tasks.json", combined)

    def test_task_tracker_cli_tests_must_exercise_the_entrypoint(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(
                "def add_task(tasks, text): return {'id': 1, 'text': text, 'done': False}\n"
                "def list_tasks(tasks): return str(tasks)\n"
                "def mark_done(tasks, item_id): return None\n"
                "def main(): pass\n",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_task_tracker.py").write_text(
                "import unittest\nfrom task_tracker import add_task\n"
                "class TestHelpers(unittest.TestCase):\n"
                "    def test_add(self): self.assertEqual(add_task([], 'x')['text'], 'x')\n",
                encoding="utf-8",
            )
            agent = Agent(None, Workspace(root), "test", reflections=False)

            gaps = agent._validate_task_tracker_contract(
                "Build a task tracker CLI and write unittest tests for CLI workflows"
            )

        self.assertTrue(any(
            "CLI-Tests rufen nur Hilfsfunktionen auf" in gap for gap in gaps
        ), gaps)

    def test_task_tracker_contract_accepts_mark_done_looping_over_enumerate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(
                "def add_task(tasks, text):\n"
                "    item = {'id': 1, 'text': text, 'done': False}\n"
                "    tasks.append(item)\n    return item\n"
                "def list_tasks(tasks): return str(tasks)\n"
                "def mark_done(tasks, item_id):\n"
                "    for index, item in enumerate(tasks):\n"
                "        if item['id'] == item_id:\n"
                "            item['done'] = True\n"
                "            return item\n"
                "    return None\n"
                "def main(): pass\n",
                encoding="utf-8",
            )
            agent = Agent(None, Workspace(root), "test", reflections=False)

            gaps = agent._validate_task_tracker_contract("Build a task tracker CLI")

        self.assertFalse(any(
            "mark_done muss das done-Feld" in gap for gap in gaps
        ), gaps)

    def test_task_tracker_contract_catches_relative_script_with_temp_cwd(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(
                "def add_task(tasks, text):\n"
                "    tasks.append({'id': 1, 'text': text, 'done': False})\n"
                "    return tasks[-1]\n",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_task_tracker.py").write_text(
                "import subprocess, sys, unittest\n"
                "class TestCLI(unittest.TestCase):\n"
                "    def test_cli(self):\n"
                "        subprocess.run([sys.executable, 'task_tracker.py'], cwd=self.tmpdir)\n",
                encoding="utf-8",
            )
            agent = Agent(None, Workspace(temp), "test", reflections=False)
            gaps = agent._validate_task_tracker_contract(
                "Build a task tracker with unittest CLI tests and temporary cwd."
            )

        self.assertTrue(any("absoluten Skriptpfad" in gap for gap in gaps), gaps)

    def test_domain_list_display_does_not_offer_ui_controls(self):
        task = (
            "Erstelle ein lokales Programm, das alle Bücher anzeigen und nach Autor suchen kann."
        )
        agent = Agent(None, None, "test", reflections=False)

        self.assertFalse(_has_ui_intent(task))
        self.assertNotIn("ui_control", _names(agent._tools_for_task(task)))

    def test_practical_application_check_offers_execution_tools(self):
        task = "Erstelle ein CLI-Programm und prüfe die fertige Anwendung praktisch."
        agent = Agent(None, None, "test", reflections=False)
        names = _names(agent._tools_for_task(task, include_test_runner=True))

        self.assertTrue(_requires_test_run(task))
        self.assertIn("run_tests", names)
        self.assertIn("shell_tool", names)

    def test_mixed_research_analysis_and_test_request_keeps_all_tool_groups(self):
        agent = Agent(None, None, "test", reflections=False)
        task = (
            "Recherchiere aktuelle pytest-Dokumentation, analysiere das Projekt "
            "und führe anschließend die Tests aus."
        )

        names = set(_names(agent._tools_for_task(task)))

        for expected in ("run_tests", "web_search", "web_fetch", "read_file", "grep"):
            self.assertIn(expected, names)

    def test_test_only_request_keeps_the_dedicated_test_tool_route(self):
        agent = Agent(None, None, "test", reflections=False)

        names = _names(agent._tools_for_task("Führe die Tests aus"))

        self.assertEqual(["run_tests"], names)

    def test_explicit_ui_panel_request_still_offers_ui_control(self):
        task = "Zeige mir das Explorer-Panel."
        agent = Agent(None, None, "test", reflections=False)

        self.assertTrue(_has_ui_intent(task))
        self.assertIn("ui_control", _names(agent._tools_for_task(task)))

    def test_web_research_phase_allows_workspace_reads_and_blocks_file_writes(self):
        import asyncio
        import tempfile
        from tools import Workspace

        task = "Recherchiere im Internet und implementiere anschließend die Datei app.py."
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "app.py"
            path.write_text("VALUE = 1\n", encoding="utf-8")
            agent = Agent(None, Workspace(temp), "test", reflections=False)
            agent.current_task = task
            messages = [{"role": "user", "content": task}]

            async def run():
                read_events = [event async for event in agent._exec_tools(
                    messages, [{"id": "read", "name": "read_file",
                                "arguments": {"path": "app.py"}}],
                )]
                write_events = [event async for event in agent._exec_tools(
                    messages, [{"id": "write", "name": "write_file",
                                "arguments": {"path": "app.py", "content": "VALUE = 2\n"}}],
                )]
                return read_events, write_events

            read_events, write_events = asyncio.run(run())

        read_result = next(event for event in read_events if event.get("type") == "tool_result")
        write_result = next(event for event in write_events if event.get("type") == "tool_result")
        self.assertTrue(read_result["ok"], read_result.get("preview"))
        self.assertFalse(write_result["ok"])
        self.assertIn("Dateiänderung blockiert", write_result.get("preview", ""))

    def test_generic_project_analysis_offers_file_tools(self):
        agent = Agent(None, None, "test", reflections=False)
        agent.current_task = "Analysiere das Projekt"
        names = _names(agent._tools_for_task())
        for tool in ("list_dir", "read_file", "grep"):
            self.assertIn(tool, names)

    def test_project_analysis_word_order_is_supported(self):
        agent = Agent(None, None, "test", reflections=False)
        agent.current_task = "Bitte das Projekt analysieren"
        names = _names(agent._tools_for_task())
        self.assertIn("list_dir", names)
        self.assertIn("read_file", names)

    def test_project_search_and_rebrand_offer_read_and_write_tools(self):
        agent = Agent(None, None, "test", reflections=False)
        agent.current_task = "Suche im Projekt nach dem Namen grcWindow."
        names = _names(agent._tools_for_task())
        for tool in ("list_dir", "read_file", "grep"):
            self.assertIn(tool, names)

        agent.current_task = (
            "Suche nach generellen Verbesserungen in seinem System und Brande "
            "es optisch um auf den Namen Yora in einem Schwarz Lila design"
        )
        names = _names(agent._tools_for_task())
        for tool in ("list_dir", "read_file", "grep", "write_file", "replace_in_file"):
            self.assertIn(tool, names)

    def test_static_binary_reverse_engineering_does_not_offer_runtime_process_tool(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)
        task = (
            "Analysiere die DLL Wldp.dll mit Reverse Engineering und Ghidra."
            "\n\nNutzer hat nach einer Unterbrechung die Fortsetzung bestätigt. "
            "Verifizierte Werkzeugergebnisse erwähnen runtime_analyze, dotnet build "
            "und Recherche online."
        )
        names = set(_names(agent._tools_for_task(task)))
        self.assertIn("analyze_binary", names)
        self.assertIn("reverse_toolkit", names)
        self.assertNotIn("runtime_analyze", names)
        self.assertNotIn("web_search", names)

    def test_static_binary_analysis_can_locate_missing_workspace_path(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)
        names = set(_names(agent._tools_for_task(
            "Du kannst jetzt REA nutzen um die wldp.dll zu analysieren"
        )))

        self.assertIn("list_dir", names)
        self.assertIn("glob_files", names)
        self.assertNotIn("runtime_analyze", names)

    def test_live_process_analysis_offers_runtime_tool(self):
        agent = Agent(None, Workspace("."), "test", reflections=False)
        names = set(_names(agent._tools_for_task(
            "Analysiere den laufenden Prozess Sample.exe mit REA und lies seine Speicherregionen."
        )))
        self.assertIn("runtime_analyze", names)

    def test_explicit_agent_workflow_actions_offer_their_tools(self):
        agent = Agent(None, None, "test", reflections=False)
        cases = (
            ("Sichere app.py als Checkpoint", "checkpoint_tool"),
            ("Merke dir diese Regel für später", "memory_tool"),
            ("Suche in der Laufhistorie nach früheren Ergebnissen", "memory_tool"),
            ("Zeige den Planstatus", "plan_tool"),
            ("Untersuche die Prozesse und Systeminfos", "process_tool"),
            ("Untersuche die Prozesse und Systeminfos", "system_tool"),
        )
        for task, expected_tool in cases:
            with self.subTest(task=task, expected_tool=expected_tool):
                names = set(_names(agent._tools_for_task(task)))
                self.assertIn(expected_tool, names)

    def test_plan_slash_command_offers_plan_tool(self):
        agent = Agent(None, None, "test", reflections=False)
        names = set(_names(agent._tools_for_task("/plan Erstelle einen Implementierungsplan")))

        self.assertIn("command_tool", names)
        self.assertIn("plan_tool", names)

    def test_external_slash_command_does_not_offer_infliction_command_catalog(self):
        agent = Agent(None, None, "test", reflections=False)
        names = set(_names(agent._tools_for_task(
            "Erstelle einen Discord-Bot mit einem /ping-Slash-Command und discord.py."
        )))

        self.assertNotIn("command_tool", names)

    def test_platform_agent_features_are_exposed_for_matching_intent(self):
        agent = Agent(None, None, "test", reflections=False)
        cases = (
            ("Verwalte meine Projektziele und Aufgaben dauerhaft", "task_tool"),
            ("Resolve direct and transitive dependencies from the lockfile", "dependency_resolution"),
            ("Install project dependencies from the existing lockfile", "dependency_installation"),
            ("Installiere Dependencies aus dem vorhandenen Lockfile", "dependency_installation"),
            ("Implementiere eine Python-CLI im Projektordner", "dependency_installation"),
            ("Erstelle einen wiederverwendbaren Workflow fuer den Release", "workflow_tool"),
            ("Teile die Recherche auf mehrere Agenten auf", "agent_mesh_tool"),
            ("Durchsuche die lokale Wissensdatenbank semantisch", "vector_tool"),
            ("Fuehre Linting und Coverage fuer das Projekt aus", "quality_tool"),
            ("Erstelle einen Cron-Zeitplan fuer den taeglichen Lauf", "schedule_tool"),
            ("Vergleiche unabhaengige Dateien parallel", "parallel_tool"),
            ("Zeige die Tokenkosten pro Modell", "cost_tool"),
            ("Verwalte mein Agentenprofil", "profile_tool"),
            ("Pruefe und verwalte Plugins", "plugin_tool"),
            ("Fuehre Datenbankmigrationen in SQLite aus", "database_tool"),
            ("Erstelle eine HTTP-End-to-End-Pruefung", "e2e_tool"),
            ("Erstelle eine GitHub Actions CI-Vorlage", "cicd_tool"),
            ("Indexiere Dokumente fuer die Vektorsuche", "vector_tool"),
            ("Ueberwache diese Website auf Aenderungen", "watch_tool"),
        )
        for task, expected_tool in cases:
            with self.subTest(task=task, expected_tool=expected_tool):
                self.assertIn(expected_tool, _names(agent._tools_for_task(task)))

    def test_long_running_completion_request_offers_persistent_task_tracker(self):
        agent = Agent(None, None, "test", reflections=False)
        tasks = (
            "Prüfe alle Module des Projekts, behebe die offenen Fehler und "
            "arbeite weiter, bis alles getestet und vollständig abgeschlossen ist.",
            "Continue the existing task and keep working until the tests pass.",
        )

        for task in tasks:
            with self.subTest(task=task):
                self.assertIn("task_tool", _names(agent._tools_for_task(task)))

    def test_goal_and_loop_slash_commands_offer_task_queue_tool(self):
        from commands import resolve_slash_invocation

        agent = Agent(None, None, "test", reflections=False)
        for command in ("/goal Build a small website", "/loop"):
            with self.subTest(command=command):
                invocation = resolve_slash_invocation(None, command)
                self.assertIsNotNone(invocation)
                self.assertIn("task_tool", _names(agent._tools_for_task(invocation["task"])))

    def test_task_queue_tool_is_not_routed_for_a_task_management_app_request(self):
        agent = Agent(None, None, "test", reflections=False)
        request = (
            "Ich brauche ein kleines Programm, mit dem ich meine Aufgaben verwalten kann. "
            "Ich möchte neue Aufgaben eintragen und erledigte abhaken."
        )
        names = _names(agent._tools_for_task(request))
        self.assertNotIn("task_tool", names)
        self.assertIn("shell_tool", names)

    def test_platform_tools_remain_hidden_for_unrelated_small_talk(self):
        agent = Agent(None, None, "test", reflections=False)
        names = set(_names(agent._tools_for_task("Wie geht es dir heute?")))
        for tool in (
            "task_tool", "workflow_tool", "agent_mesh_tool", "vector_tool",
            "quality_tool", "schedule_tool", "parallel_tool", "cost_tool",
            "profile_tool", "plugin_tool", "database_tool", "e2e_tool",
            "cicd_tool", "watch_tool",
        ):
            self.assertNotIn(tool, names)

    def test_every_platform_tool_has_an_intent_route(self):
        from platform_schemas import PLATFORM_FUNCS

        already_routed = {"shell_tool", "process_tool", "system_tool"}
        self.assertEqual(
            set(_PLATFORM_TOOL_INTENTS),
            set(PLATFORM_FUNCS) - already_routed,
        )

    def test_every_platform_intent_marker_reaches_its_schema(self):
        from agent import _PLATFORM_TOOL_INTENTS

        agent = Agent(None, None, "test", reflections=False)
        for tool_name, markers in _PLATFORM_TOOL_INTENTS.items():
            for marker in markers:
                with self.subTest(tool=tool_name, marker=marker):
                    routed = _names(agent._tools_for_task(marker))
                    self.assertIn(tool_name, routed)

    def test_core_research_and_file_intents_have_german_and_english_routes(self):
        agent = Agent(None, None, "test", reflections=False)
        cases = (
            ("Check whether these Python packages have compatible versions", "version_compatibility"),
            ("Prüfe die Versionskompatibilität der Python-Abhängigkeiten", "version_compatibility"),
            ("Search the PyPI package registry for a TOML parser", "package_registry"),
            ("Durchsuche PyPI nach einer TOML-Bibliothek", "package_registry"),
            ("Find GitHub repositories that implement an HTTP client", "repository_search"),
            ("Suche auf GitHub nach Repositories für HTTP-Clients", "repository_search"),
            ("Create an analysis contract for this binary file", "analysis_contract"),
            ("Erstelle einen Analysevertrag für sample.bin", "analysis_contract"),
            ("Prepare defensive research notes for static file analysis", "defensive_research"),
            ("Erstelle defensive Forschungsnotizen zur statischen Dateianalyse", "defensive_research"),
            ("Create a Python venv for this project", "environment_tool"),
            ("Erstelle eine virtuelle Python-Umgebung für das Projekt", "environment_tool"),
            ("Öffne den Lab-Modus und starte die freigegebene Testdatei", "lab_control"),
            ("Search project knowledge for the earlier architecture decision", "project_control"),
            ("Suche im Projektwissen nach der Architekturentscheidung", "project_control"),
            ("Find a verified solution from the solution history", "solution_history_tool"),
            ("Finde verifizierte Lösungen aus der Lösungshistorie", "solution_history_tool"),
            ("Show the available slash commands", "command_tool"),
            ("Liste die verfügbaren Slash-Befehle auf", "command_tool"),
            ("Find files matching src/**/*.py", "glob_files"),
            ("Finde Dateien anhand des Musters src/**/*.py", "glob_files"),
            ("Copy this file into the backup folder", "copy_tool"),
            ("Kopiere diese Datei in den Backup-Ordner", "copy_tool"),
        )

        for task, expected_tool in cases:
            with self.subTest(task=task):
                self.assertIn(expected_tool, _names(agent._tools_for_task(task)))

    def test_dangling_read_announcement_is_detected(self):
        self.assertTrue(_has_unfulfilled_read_announcement(
            "Das Projekt ist ein C++-Modul. Ich lese die Hauptdateien, "
            "um den Zweck zu verstehen."
        ))
        self.assertTrue(_has_unfulfilled_read_announcement(
            "Struktur: core/, tests/. Als naechstes untersuche ich die Features."
        ))
        self.assertFalse(_has_unfulfilled_read_announcement(
            "Ich habe die Hauptdateien gelesen. Das Projekt ist ein C++-Modul."
        ))
        self.assertFalse(_has_unfulfilled_read_announcement(
            "Die Analyse ist abgeschlossen."
        ))

    def test_real_chat_announcements_are_detected(self):
        """Exakte Formulierungen aus dem Nutzer-Verlauf duerfen nicht stehen bleiben."""
        self.assertTrue(_has_unfulfilled_read_announcement(
            "Ich beginne also mit einem grep nach \"grcWindow\" im gesamten "
            "Projekt, um die betroffenen Dateien zu identifizieren."
        ))
        self.assertTrue(_has_unfulfilled_read_announcement(
            "Okay, ich beginne. Ich suche zunächst alle Dateien im Workspace "
            "auf das Vorkommen des Strings \"grcWindow\", um die Stellen zu "
            "identifizieren, die umbenannt werden muessen."
        ))
        self.assertTrue(_has_unfulfilled_read_announcement(
            "Ich muss die SDK/CPed-Implementierung prüfen (z.B. Update(), "
            "GetBoneList(), GetVelocity()). Zudem wäre ein Blick auf main.cpp "
            "sinnvoll. Soll ich nun: SDK/CPed.cpp lesen oder zuerst main.cpp "
            "ansehen?"
        ))
        self.assertTrue(_has_unfulfilled_read_announcement(
            "Ich habe die Hauptdateien gelesen. Als naechstes untersuche ich "
            "die SDK-Offsets."
        ))
        self.assertFalse(_has_unfulfilled_read_announcement(
            "Ich habe alle relevanten Dateien gelesen. Die Analyse ist abgeschlossen."
        ))

    def test_long_binary_analysis_plan_is_detected_as_unfulfilled(self):
        answer = (
            "Ich habe hier im Workspace eine Datei `system.dll` gefunden. "
            "Ich muss die Datei selbst ansehen.\n\n"
            "Erste Schritte:\n"
            "1. Prüfen, ob die Datei im aktuellen Projektordner liegt und wie groß sie ist.\n"
            "2. Einen statischen Analyse-Scan laufen lassen (`analyze_binary`), um Format, "
            "Sections, Imports und Strings zu bekommen. Das gibt mir einen ersten Eindruck, "
            "ohne die Datei auszuführen.\n"
            "3. Wenn das Ergebnis unklar ist, würde ich tiefergehend mit dem "
            "Reverse-Engineering-Toolkit arbeiten.\n\n"
            "Also: Liste zuerst die Dateien im Projektordner, um sicherzustellen, dass "
            "`system.dll` dort liegt."
        )

        self.assertTrue(_has_unfulfilled_read_announcement(answer))

    def test_binary_read_recovery_routes_to_binary_tools(self):
        from agent import _read_announcement_recovery_guidance

        guidance = _read_announcement_recovery_guidance(
            None, "Das ist doch keine normale system.dll? Darin ist etwas versteckt",
        )

        self.assertIn("INTERNAL BINARY ANALYSIS RECOVERY", guidance)
        self.assertIn("analyze_binary", guidance)
        self.assertIn("system.dll", guidance)
        self.assertIn("ghidra_decompile", guidance)

    def test_rea_summary_announcement_recovers_with_exact_paging_evidence(self):
        import json
        from agent import _read_announcement_recovery_guidance

        parent_id = "ev_" + "a" * 64
        messages = [{
            "role": "tool",
            "name": "mcp__rea__list_procedures",
            "content": "[MCP:rea:list_procedures]\n" + json.dumps({
                "evidence_id": "ev_" + "b" * 64,
                "normalized_result": {
                    "parent_evidence_id": parent_id,
                    "procedure_count": 34,
                    "returned_count": 20,
                },
            }),
        }]

        guidance = _read_announcement_recovery_guidance(
            None, "Analysiere die Funktionen aus dem bereits geöffneten Binary.", messages,
        )

        self.assertIn("mcp__rea__inspect_analysis_view", guidance)
        self.assertIn(parent_id, guidance)
        self.assertIn("native-inventory", guidance)
        self.assertIn("coverage.next_offset", guidance)
        self.assertIn("mcp__rea__analyze_function", guidance)
        self.assertNotIn("INTERNAL BINARY ANALYSIS RECOVERY", guidance)

    def test_rea_summary_recovery_executes_the_advertised_paging_tool(self):
        import asyncio
        import json
        import tempfile
        from unittest.mock import patch
        from tools import Workspace

        parent_id = "ev_" + "c" * 64
        result_id = "ev_" + "d" * 64

        class ReaPagingModel:
            def __init__(self, target):
                self.target = target
                self.calls = []

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                step = len(self.calls)
                if step == 1:
                    yield {"kind": "tool", "id": "open", "name": "mcp__rea__open_binary",
                           "arguments": {"path": self.target}}
                elif step == 2:
                    yield {"kind": "tool", "id": "inventory", "name": "mcp__rea__list_procedures",
                           "arguments": {"detail": "summary"}}
                elif step == 3:
                    yield {"kind": "content", "text": (
                        "Ich lese jetzt die fehlenden Procedure-Seiten aus der Summary und mache danach weiter."
                    )}
                elif step == 4:
                    yield {"kind": "tool", "id": "page", "name": "mcp__rea__inspect_analysis_view",
                           "arguments": {
                               "source": {"kind": "retained-evidence", "evidence_id": parent_id},
                               "view": {"kind": "native-inventory", "offset": 0, "limit": 32},
                           }}
                else:
                    yield {"kind": "content", "text": "Die Procedure-Seite wurde aus der vorhandenen REA-Evidence geladen."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        names = ("open_binary", "list_procedures", "inspect_analysis_view")
        schemas = [{"type": "function", "function": {
            "name": f"mcp__rea__{name}",
            "parameters": {"type": "object", "properties": {}},
        }} for name in names]
        with tempfile.TemporaryDirectory() as temp:
            target = str(Path(temp) / "sample.dll")
            Path(target).write_bytes(b"MZ synthetic fixture")
            task = f"Read-only static analysis of {target}; load its procedure inventory."
            model = ReaPagingModel(target)
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            list_result = "[MCP:rea:list_procedures]\n" + json.dumps({
                "evidence_id": result_id,
                "normalized_result": {
                    "parent_evidence_id": parent_id,
                    "procedure_count": 34,
                    "returned_count": 20,
                },
            })
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={
                    "rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"},
                }),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=schemas),
                patch("mcp_client.MCP_MANAGER.readonly_tool_names", create=True,
                      return_value={f"mcp__rea__{name}" for name in names}),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={"rea": ""}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
                patch("mcp_client.MCP_MANAGER.call_with_content", side_effect=[
                    (True, '{"opened":true}', ()),
                    (True, list_result, ()),
                    (True, "[MCP:rea:inspect_analysis_view]\n" + json.dumps({"rows": []}), ()),
                ]) as mcp_call,
            ):
                async def consume():
                    return [event async for event in agent.run(
                        [{"role": "user", "content": task}], task, persist=False,
                    )]

                events = asyncio.run(consume())

        self.assertEqual(mcp_call.call_count, 3, [
            (event.get("type"), event.get("name"), event.get("preview"))
            for event in events
        ])
        self.assertEqual(mcp_call.call_args_list[2].args[1], "mcp__rea__inspect_analysis_view")
        self.assertEqual(mcp_call.call_args_list[2].args[2]["source"]["evidence_id"], parent_id)
        self.assertIn("INTERNAL REA PAGING RECOVERY", model.calls[3]["messages"][-1]["content"])
        self.assertTrue(any(event.get("type") == "tool_result"
                            and event.get("name") == "mcp__rea__inspect_analysis_view"
                            and event.get("ok") for event in events))

    def test_textual_list_dir_is_recovered_for_a_generic_analysis_task(self):
        """Der exakte Fall aus dem Chat: list_dir als Text darf nicht stehen bleiben."""
        import asyncio

        class TextualModel:
            async def stream_chat(self, **_kwargs):
                yield {"kind": "content", "text": (
                    "list_dir(path='F:\\FiveM External Base')"
                )}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "Analysiere das Projekt"
        agent = Agent(TextualModel(), None, "test", reflections=False)
        agent.current_task = task
        self.assertIn("list_dir", _names(agent._tools_for_task()),
                      "Voraussetzung: list_dir wird angeboten")

        async def run():
            sink = {}
            return [event async for event in agent._call(
                [{"role": "user", "content": task}], sink,
                think=False, temperature=0.1,
            )], sink

        events, sink = asyncio.run(run())
        self.assertEqual(
            [(call["name"], call["arguments"]) for call in sink["calls"]],
            [("list_dir", {"path": "F:\\FiveM External Base"})],
        )
        self.assertTrue(any(
            event.get("type") == "provider_reset"
            and event.get("reason") == "textual_tool_recovery"
            for event in events
        ))

    def test_read_announcement_without_tool_is_flagged_for_recovery(self):
        import asyncio

        class AnnouncingModel:
            async def stream_chat(self, **_kwargs):
                yield {"kind": "content", "text": (
                    "Ich sehe eine C++-Lösung. Ich lese jetzt main.cpp, "
                    "um den Einstiegspunkt zu verstehen."
                )}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "Analysiere das Projekt"
        agent = Agent(AnnouncingModel(), None, "test", reflections=False)
        agent.current_task = task

        async def run():
            sink = {}
            await asyncio.sleep(0)
            return [event async for event in agent._call(
                [{"role": "user", "content": task}], sink,
                think=False, temperature=0.1,
            )], sink

        _events, sink = asyncio.run(run())
        self.assertEqual(sink.get("err"), "read_announcement_without_tool")
        self.assertEqual(sink.get("calls"), [])

    def test_coding_recovery_after_read_announcement_targets_first_missing_artifact(self):
        import tempfile
        from pathlib import Path
        from tools import Workspace
        from agent import _missing_artifact_action_guidance, _read_announcement_recovery_guidance

        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "create bot", reflections=False)
            task = "Create bot.py, tests/test_bot.py, and README.md"
            missing = agent._first_missing_requested_artifact(task)
        self.assertEqual(missing, "bot.py")
        guidance = _read_announcement_recovery_guidance(missing)
        self.assertIn('write_file(path="bot.py", content=...)', guidance)
        self.assertIn("keine zusaetzliche Workspace-Inspektion", guidance)
        self.assertNotIn("list_dir", guidance)
        action_guidance = _missing_artifact_action_guidance("bot.py")
        self.assertIn('write_file(path="bot.py", content=...)', action_guidance)
        self.assertIn("direkte Agentenwerkzeug", action_guidance)

    def test_read_recovery_stays_read_only_when_no_artifact_is_missing(self):
        from agent import _read_announcement_recovery_guidance

        guidance = _read_announcement_recovery_guidance(None)
        self.assertIn("list_dir, read_file oder grep", guidance)
        self.assertIn("schreibe keine Dateien", guidance)

    def test_announced_work_is_recovered_into_a_real_tool_call(self):
        """Der Nutzer-Verlauf: 'Ich beginne ...' muss zum echten grep fuehren."""
        import asyncio
        import tempfile
        from tools import Workspace

        class TwoStepModel:
            def __init__(self):
                self.calls = []

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    yield {"kind": "content", "text": (
                        "Ich beginne also mit einem grep nach grcWindow im "
                        "gesamten Projekt, um die betroffenen Dateien zu identifizieren."
                    )}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                elif len(self.calls) == 2:
                    yield {"kind": "tool", "id": "grep-1", "name": "grep",
                           "arguments": {"pattern": "grcWindow"}}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                else:
                    yield {"kind": "content", "text": "Gefunden: grcWindow in main.cpp."}
                    yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "Suche im Projekt nach dem Namen grcWindow."
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "main.cpp").write_text("grcWindow\n", encoding="utf-8")
            model = TwoStepModel()
            agent = Agent(model, Workspace(temp), "test", reflections=False)

            async def consume():
                return [event async for event in agent.run(
                    [{"role": "user", "content": task}], task, persist=False,
                )]

            events = asyncio.run(consume())

        self.assertEqual(len(model.calls), 3)
        self.assertTrue(any(
            "INTERNAL READ RECOVERY" in str(message.get("content") or "")
            for message in model.calls[1]["messages"]
        ))
        self.assertTrue(any(
            event.get("type") == "tool_start" and event.get("name") == "grep"
            for event in events
        ))
        final = next(event for event in reversed(events) if event.get("type") == "final")
        self.assertIn("grep", final.get("tools_used", []))
        self.assertFalse(final.get("mutated"))

    def test_functionality_analysis_offers_read_tools(self):
        """'Jetzt analysier die funktionalität' darf nicht werkzeuglos enden."""
        agent = Agent(None, None, "test", reflections=False)
        agent.current_task = "Jetzt analysier die funktionalität"
        names = _names(agent._tools_for_task())
        for tool in ("list_dir", "read_file", "grep"):
            self.assertIn(tool, names)

    def test_continue_research_uses_the_prior_task_from_history(self):
        """'Mach weiter Research' darf nicht nach dem Thema fragen."""
        from agent import resolve_task

        prior = "Reflektiere es immer weiter und mach immer mehr research um unser System zu perfektionieren"
        task = "Mach weiter Research und suche nach verbesserungen"
        messages = [
            {"role": "user", "content": prior},
            {"role": "assistant", "content": "Ich analysiere CFramework und suche Verbesserungen."},
            {"role": "user", "content": "Ja, mach weiter."},
            {"role": "assistant", "content": "Worüber soll ich genau forschen?"},
            {"role": "user", "content": task},
        ]
        resolved = resolve_task(messages, task)
        self.assertIn("research", resolved.casefold())
        self.assertIn(prior.casefold(), resolved.casefold())
        self.assertNotEqual(resolved.strip(), task.strip())

    def test_bare_windows_path_textual_call_is_recovered(self):
        """Exakt der gemeldete Verlauf: list_dir(F:\\Ordner mit Leerzeichen)."""
        import asyncio

        class TextualModel:
            async def stream_chat(self, **_kwargs):
                yield {"kind": "content", "text": (
                    "Ich analysiere den Code im Ordner FC:\\FiveM External Base, "
                    "beginne mit der Struktur und prüfe dann die Funktionalität "
                    "von CFramework.\n"
                    "list_dir(F:\\FiveM External Base)"
                )}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "Jetzt analysier die funktionalität"
        agent = Agent(TextualModel(), None, "test", reflections=False)
        agent.current_task = task
        self.assertIn("list_dir", _names(agent._tools_for_task()))

        async def run():
            sink = {}
            await asyncio.sleep(0)
            return [event async for event in agent._call(
                [{"role": "user", "content": task}], sink,
                think=False, temperature=0.1,
            )], sink

        events, sink = asyncio.run(run())
        self.assertEqual(
            [(call["name"], call["arguments"]) for call in sink["calls"]],
            [("list_dir", {"path": "F:\\FiveM External Base"})],
        )
        self.assertTrue(any(
            event.get("type") == "provider_reset"
            and event.get("reason") == "textual_tool_recovery"
            for event in events
        ))

    def test_textual_call_rejects_shell_metacharacters(self):
        agent = Agent(None, None, "test", reflections=False)
        agent.current_task = "Analysiere das Projekt"
        schemas = agent._tools_for_task()
        calls = _recover_textual_tool_calls(
            "list_dir(F:\\Projekt; calc.exe)", schemas,
        )
        self.assertEqual(calls, [])

    def test_detail_log_records_thinking_decisions_and_tool_arguments(self):
        """Das neue Run-Log muss genau die gemeldeten Luecken im Detail speichern."""
        import asyncio
        import tempfile
        from tools import Workspace

        class RecordingStore:
            def __init__(self):
                self.events: list[dict] = []

            def append_run_event(self, pid, event):
                self.events.append(dict(event))
                return True

            def search_knowledge(self, pid, query, **_kwargs):
                return []

        class LoggingModel:
            def __init__(self):
                self.calls = 0

            async def stream_chat(self, **_kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield {"kind": "thinking", "text": "Ich pruefe zuerst die Struktur."}
                    yield {"kind": "content", "text": (
                        "Ich analysiere den Code im Ordner F:\\FiveM External Base.\n"
                        "list_dir(F:\\FiveM External Base)"
                    )}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                else:
                    yield {"kind": "content", "text": "Analyse abgeschlossen."}
                    yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "Jetzt analysier die funktionalität"
        with tempfile.TemporaryDirectory() as temp:
            store = RecordingStore()
            model = LoggingModel()
            agent = Agent(
                model, Workspace(temp), "test", reflections=False,
                project_store=store, project_id="abcdef123456",
            )

            async def consume():
                return [event async for event in agent.run(
                    [{"role": "user", "content": task}], task, persist=False,
                )]

            events = asyncio.run(consume())

        recorded = store.events
        kinds = {event.get("event") for event in recorded}
        for kind in (
            "run_started", "agent_model_call", "agent_thought", "agent_answer",
            "tool_started", "tool_finished", "agent_decision", "agent_final",
            "run_finished",
        ):
            self.assertIn(kind, kinds)
        model_call = next(
            event for event in recorded if event["event"] == "agent_model_call"
        )
        self.assertIn("list_dir", model_call["text"])
        self.assertEqual(model_call["model_name"], "test")
        thought = next(event for event in recorded if event["event"] == "agent_thought")
        self.assertIn("Struktur", thought["text"])
        self.assertEqual(thought["category"], "gedanke")
        self.assertIn("seq", thought)
        started = next(event for event in recorded if event["event"] == "tool_started")
        self.assertIn("FiveM External Base", started["arguments"])
        self.assertIn("path", started["arguments"])
        finished = next(event for event in recorded if event["event"] == "tool_finished")
        self.assertIsInstance(finished.get("elapsed_ms"), (int, float))
        self.assertTrue(any(event.get("type") == "thinking" for event in events))
