import unittest
import ast
import tempfile
from pathlib import Path

import agent
from tools import Workspace


class AgentTestProgressTests(unittest.TestCase):
    def test_nonrepeat_test_error_names_the_correct_runner(self):
        python_hint = agent._check_not_repeated_guidance("run_tests")
        node_hint = agent._check_not_repeated_guidance("run_project_check")

        self.assertIn("Python-unittest", python_hint)
        self.assertIn("run_project_check(system='node', action='test')", python_hint)
        self.assertIn("run_tests", node_hint)

    def test_project_check_failure_signature_ignores_runtime_noise(self):
        first = (
            "PROJECT CHECK FAILED: node test (Exit 1)\n"
            "✖ theme toggle (1.22ms)\nTypeError: toggle.addEventListener is not a function\n"
            " at tests/app.test.cjs:42:8\nduration_ms 73.4"
        )
        second = first.replace("1.22ms", "18.8ms").replace(":42:8", ":99:12").replace("73.4", "121.7")

        self.assertEqual(
            agent._project_check_failure_signature(first),
            agent._project_check_failure_signature(second),
        )
        self.assertNotEqual(
            agent._project_check_failure_signature(first),
            agent._project_check_failure_signature(first.replace(
                "addEventListener is not a function", "listener is undefined",
            )),
        )

    def test_identical_file_mutation_is_blocked_after_its_last_failure(self):
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "m1", "function": {"name": "replace_in_file", "arguments": {
                    "path": "tests/app.test.cjs", "old_text": "stale", "new_text": "fixed",
                }},
            }]},
            {"role": "tool", "tool_call_id": "m1", "name": "replace_in_file",
             "content": "FEHLER: alter Text kommt 0-mal vor."},
        ]

        blocked = agent._duplicate_failed_file_mutation(messages, "replace_in_file", {
            "path": "tests/app.test.cjs", "old_text": "stale", "new_text": "fixed",
        })

        self.assertIn("identische fehlgeschlagene", blocked.casefold())

    def test_file_mutation_retry_is_allowed_after_successful_change_to_same_path(self):
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "m1", "function": {"name": "replace_in_file", "arguments": {
                    "path": "tests/app.test.cjs", "old_text": "stale", "new_text": "fixed",
                }},
            }]},
            {"role": "tool", "tool_call_id": "m1", "name": "replace_in_file",
             "content": "FEHLER: alter Text kommt 0-mal vor."},
            {"role": "assistant", "tool_calls": [{
                "id": "m2", "function": {"name": "write_file", "arguments": {
                    "path": "tests/app.test.cjs", "content": "fresh source",
                }},
            }]},
            {"role": "tool", "tool_call_id": "m2", "name": "write_file",
             "content": "Aktualisiert: tests/app.test.cjs"},
        ]

        self.assertEqual(
            agent._duplicate_failed_file_mutation(messages, "replace_in_file", {
                "path": "tests/app.test.cjs", "old_text": "stale", "new_text": "fixed",
            }),
            "",
        )

    def test_project_check_failure_recovery_carries_exact_failure_and_source_context(self):
        failure = (
            "PROJECT CHECK FAILED: node test (Exit 1)\n"
            "AssertionError: expected false, got true\n"
            "at tests/app.test.cjs:87:10"
        )

        guidance = agent._project_check_recovery_guidance(
            failure, "--- tests/app.test.cjs ---\nclassList.toggle(name, force)"
        )

        self.assertIn("Projektcheck ist fehlgeschlagen", guidance)
        self.assertIn("AssertionError: expected false, got true", guidance)
        self.assertIn("classList.toggle(name, force)", guidance)
        self.assertIn("Vergleiche den Test bzw. dessen Fixtures mit", guidance)
        self.assertIn("wirklichen Dateiaenderung", guidance)
        self.assertEqual(agent._project_check_recovery_guidance("tool unavailable"), "")

    def test_test_progress_message_distinguishes_passed_from_unparsed(self):
        self.assertEqual(agent._test_progress_message("passed"), "Alle Tests bestanden.")
        self.assertEqual(
            agent._test_progress_message(None),
            "Der Testlauf lieferte kein auswertbares Ergebnis.",
        )

    def test_duplicate_recovery_budget_is_per_signature_and_globally_bounded(self):
        recovered = set()

        self.assertTrue(agent._claim_duplicate_recovery("read:a", recovered))
        self.assertFalse(agent._claim_duplicate_recovery("read:a", recovered))
        self.assertTrue(agent._claim_duplicate_recovery("write:b", recovered))
        self.assertTrue(agent._claim_duplicate_recovery("run_tests:c", recovered))
        self.assertFalse(agent._claim_duplicate_recovery("delete:d", recovered))

    def test_missing_import_recovery_distinguishes_dependency_from_test_failure(self):
        guidance = agent._missing_import_repair_guidance(
            "ModuleNotFoundError: No module named 'discord'",
            "Create a discord.py bot with /ping and offline unit tests.",
        ).casefold()

        self.assertIn("discord", guidance)
        self.assertIn("abhängigkeitsmanifest", guidance)
        self.assertIn("offline-tests", guidance)
        self.assertIn("ueberspringe sie nicht", guidance)
        self.assertIn("discord_logic.py", guidance)
        self.assertIn("require_token", guidance)
        self.assertIn("ping_response", guidance)

    def test_repair_guidance_does_not_treat_assertion_location_as_test_bug(self):
        guidance = agent._test_assertion_repair_guidance().casefold()

        self.assertIn("assertion-traceback zeigt den fehlgeschlagenen vergleich", guidance)
        self.assertIn("prüfe den produktcode anhand des auftrags", guidance)
        self.assertIn("ändere den test nur, wenn seine erwartung nachweislich falsch ist", guidance)
        self.assertNotIn("repariere zuerst genau diese testdatei", guidance)

    def test_test_files_are_not_product_code_revisions(self):
        for path in ("tests/test_books.py", "src/book_test.py", "testing/helpers.py"):
            with self.subTest(path=path):
                self.assertTrue(agent._is_python_test_path(path))

        for path in ("src/book_manager.py", "app/main.py"):
            with self.subTest(path=path):
                self.assertFalse(agent._is_python_test_path(path))

    def test_editing_only_the_test_does_not_hide_same_failed_test_set(self):
        failure = (
            "TESTS FEHLGESCHLAGEN (Exit 1)\n"
            "test_search (tests.test_books.TestBooks.test_search) ... FAIL\n"
        )
        messages = [
            {"role": "tool", "name": "run_tests", "content": failure},
            {"role": "tool", "name": "replace_in_file", "content": "Ersetzt 1 Vorkommen."},
            {"role": "tool", "name": "run_tests", "content": failure},
        ]

        self.assertTrue(agent._test_retry_failure_is_unchanged(
            messages, [0, 0], "failed",
        ))

    def test_same_failed_project_check_is_not_repeated_without_a_file_change(self):
        failure = "PROJECT CHECK FAILED: node test (Exit 1)\nSyntaxError"
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "check-1", "function": {"name": "run_project_check",
                "arguments": '{"system":"node","action":"test","path":"tests"}'},
            }]},
            {"role": "tool", "tool_call_id": "check-1", "name": "run_project_check",
             "content": failure},
        ]

        repeated = agent._unchanged_check_output(
            messages, "run_project_check",
            {"system": "node", "action": "test", "path": "tests"},
        )
        changed_messages = messages + [
            {"role": "assistant", "tool_calls": [{
                "id": "edit-1", "function": {"name": "write_file",
                "arguments": '{"path":"tests/app.test.cjs","content":"fixed"}'},
            }]},
            {"role": "tool", "tool_call_id": "edit-1", "name": "write_file",
             "content": "Erstellt: tests/app.test.cjs"},
        ]
        after_edit = agent._unchanged_check_output(
            changed_messages, "run_project_check",
            {"system": "node", "action": "test", "path": "tests"},
        )

        self.assertEqual(repeated, failure)
        self.assertEqual(after_edit, "")

    def test_noop_write_does_not_invalidate_failed_check(self):
        failure = "PROJECT CHECK FAILED: node test (Exit 1)\nSyntaxError"
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "check-1", "function": {"name": "run_project_check",
                "arguments": '{"system":"node","action":"test","path":"tests"}'},
            }]},
            {"role": "tool", "tool_call_id": "check-1", "name": "run_project_check",
             "content": failure},
            {"role": "assistant", "tool_calls": [{
                "id": "edit-1", "function": {"name": "write_file",
                "arguments": '{"path":"tests/app.test.cjs","content":"same"}'},
            }]},
            {"role": "tool", "tool_call_id": "edit-1", "name": "write_file",
             "content": "Keine Aenderung vorgenommen: tests/app.test.cjs enthaelt bereits exakt diesen Inhalt."},
        ]

        self.assertEqual(
            agent._unchanged_check_output(
                messages, "run_project_check",
                {"system": "node", "action": "test", "path": "tests"},
            ),
            failure,
        )

    def test_passed_check_is_reused_until_a_file_changes(self):
        passed = "TESTS BESTANDEN\nRan 2 tests"
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "test-1", "function": {"name": "run_tests",
                "arguments": '{"path":"tests"}'},
            }]},
            {"role": "tool", "tool_call_id": "test-1", "name": "run_tests",
             "content": passed},
        ]

        self.assertEqual(
            agent._unchanged_check_output(messages, "run_tests", {"path": "tests"}),
            passed,
        )

    def test_python_suite_is_not_invalidated_by_a_separate_node_test_edit(self):
        passed = "TESTS BESTANDEN\nRan 4 tests"
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "test-1", "function": {"name": "run_tests",
                "arguments": '{"path":"tests"}'},
            }]},
            {"role": "tool", "tool_call_id": "test-1", "name": "run_tests",
             "content": passed},
            {"role": "assistant", "tool_calls": [{
                "id": "edit-1", "function": {"name": "write_file",
                "arguments": '{"path":"tests/app.test.cjs","content":"changed"}'},
            }]},
            {"role": "tool", "tool_call_id": "edit-1", "name": "write_file",
             "content": "Aktualisiert: tests/app.test.cjs"},
        ]

        self.assertEqual(
            agent._unchanged_check_output(messages, "run_tests", {"path": "tests"}),
            passed,
        )

    def test_node_check_is_not_invalidated_by_python_test_file_edit(self):
        passed = "PROJECT CHECK PASSED: node test\npass 1"
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "check-1", "function": {"name": "run_project_check",
                "arguments": '{"system":"node","action":"test","path":"tests"}'},
            }]},
            {"role": "tool", "tool_call_id": "check-1", "name": "run_project_check",
             "content": passed},
            {"role": "assistant", "tool_calls": [{
                "id": "edit-1", "function": {"name": "write_file",
                "arguments": '{"path":"tests/test_site.py","content":"changed"}'},
            }]},
            {"role": "tool", "tool_call_id": "edit-1", "name": "write_file",
             "content": "Aktualisiert: tests/test_site.py"},
        ]

        self.assertEqual(
            agent._unchanged_check_output(
                messages, "run_project_check",
                {"system": "node", "action": "test", "path": "tests"},
            ),
            passed,
        )

    def test_same_failed_python_suite_is_not_repeated_without_a_file_change(self):
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "test-1", "function": {"name": "run_tests",
                "arguments": '{"path":"tests"}'},
            }]},
            {"role": "tool", "tool_call_id": "test-1", "name": "run_tests",
             "content": "TESTS FEHLGESCHLAGEN (Exit 1)\nAssertionError"},
        ]

        self.assertIn(
            "AssertionError",
            agent._unchanged_check_output(messages, "run_tests", {"path": "tests"}),
        )

    def test_validator_detects_test_that_replaces_its_subject_with_lambda(self):
        source = '''
class TestLibrary:
    def test_search(self):
        self.library.search = lambda query: ["fake result"]
        self.library.search("term")
'''
        findings = agent._overridden_test_subjects(ast.parse(source))
        self.assertEqual(len(findings), 1)
        self.assertIn("test_search", findings[0])

    def test_validator_accepts_test_calling_real_subject(self):
        source = '''
class TestLibrary:
    def test_search(self):
        self.library.add("title")
        self.library.search("title")
'''
        self.assertEqual(agent._overridden_test_subjects(ast.parse(source)), [])

    def test_validator_detects_mock_and_patch_replacement_of_the_test_subject(self):
        sources = [
            '''
from unittest.mock import Mock
class TestLibrary:
    def test_search(self):
        self.library.search = Mock(return_value=["fake"])
        self.library.search("term")
''',
            '''
from unittest.mock import patch
class TestLibrary:
    def test_search(self):
        with patch.object(self.library, "search", return_value=["fake"]):
            self.library.search("term")
''',
        ]
        for source in sources:
            with self.subTest(source=source):
                self.assertTrue(agent._overridden_test_subjects(ast.parse(source)))

    def test_workspace_test_validation_reports_mocked_subject(self):
        source = '''
import unittest
class TestLibrary(unittest.TestCase):
    def test_search(self):
        self.library.search = lambda query: ["fake result"]
        self.library.search("term")
'''
        with tempfile.TemporaryDirectory() as temp:
            tests = Path(temp) / "tests"
            tests.mkdir()
            (tests / "test_library.py").write_text(source, encoding="utf-8")
            instance = agent.Agent(None, Workspace(temp), "test", reflections=False)
            gaps = instance._validate_python_test_placement({"tests/test_library.py"})
            unchanged_gaps = instance._validate_python_test_placement(set())

        self.assertTrue(gaps)
        self.assertIn("echte Produktmethode", gaps[0])
        self.assertFalse(unchanged_gaps)

    def test_syntax_diagnostic_includes_current_numbered_test_source(self):
        source = (
            "import unittest\n"
            "class TestBroken(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertTrue(True)\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n"
            "        with open('tasks.json', 'w') as handle:\n"
            "            handle.write('[]')\n"
        )
        with tempfile.TemporaryDirectory() as temp:
            tests = Path(temp) / "tests"
            tests.mkdir()
            (tests / "test_broken.py").write_text(source, encoding="utf-8")
            instance = agent.Agent(None, Workspace(temp), "test", reflections=False)
            gaps = instance._validate_python_test_placement({"tests/test_broken.py"})

        self.assertTrue(gaps)
        self.assertIn("Syntaxfehler in tests/test_broken.py Zeile 7", gaps[0])
        self.assertIn("7|         with open('tasks.json'", gaps[0])
        self.assertIn("Korrigiere die gezeigte Stelle", gaps[0])


if __name__ == "__main__":
    unittest.main()
