import json
import tempfile
import unittest
from pathlib import Path

from solution_history import get_solution, list_solutions, record_solution


class SolutionHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text("VALUE = 7\n", encoding="utf-8")
        self.events = [
            {"run_id": "run-1", "task_id": "task-1", "step_id": "run-1:tool-1",
             "event": "tool_started", "tool_name": "run_tests", "arguments": '{"path":"tests"}'},
            {"run_id": "run-1", "task_id": "task-1", "step_id": "run-1:tool-1",
             "event": "tool_finished", "tool_name": "run_tests", "status": "completed",
             "ok": True, "output_preview": "TESTS BESTANDEN\\nRan 12 tests in 0.1s"},
        ]

    def tearDown(self):
        self.temp.cleanup()

    def test_record_requires_a_successful_test_run_and_existing_sources(self):
        with self.assertRaisesRegex(ValueError, "erfolgreichen run_tests"):
            record_solution(self.root, [], run_id="run-1", title="Fix", summary="Fixed",
                            valid_for="Python 3", file_refs=["src/app.py"])
        with self.assertRaisesRegex(ValueError, "Workspace"):
            record_solution(self.root, self.events, run_id="run-1", title="Fix", summary="Fixed",
                            valid_for="Python 3", file_refs=["../outside.py"])

    def test_record_binds_test_evidence_and_file_hashes_and_detects_staleness(self):
        row = record_solution(
            self.root, self.events, run_id="run-1", title="Parser fix",
            summary="Reject malformed JSON without retry loops.",
            valid_for="Current JSON parser and Python 3.13.", file_refs=["src/app.py"],
        )

        self.assertEqual(row["test_evidence"]["tool"], "run_tests")
        self.assertIn("TESTS BESTANDEN", row["test_evidence"]["output"])
        self.assertEqual(len(row["file_hashes"]["src/app.py"]), 64)
        self.assertTrue((self.root / ".infliction" / "solution-history.json").is_file())
        [current] = list_solutions(self.root)
        self.assertEqual(current["freshness"], "current")
        self.assertEqual(get_solution(self.root, row["id"])["title"], "Parser fix")

        (self.root / "src" / "app.py").write_text("VALUE = 8\n", encoding="utf-8")
        [stale] = list_solutions(self.root, query="parser")
        self.assertEqual(stale["freshness"], "stale")

    def test_test_result_must_be_successful_and_explicitly_report_pass(self):
        failed = [dict(self.events[0]), {**self.events[1], "ok": False, "status": "failed"}]
        with self.assertRaisesRegex(ValueError, "erfolgreichen run_tests"):
            record_solution(self.root, failed, run_id="run-1", title="Fix", summary="Fixed",
                            valid_for="Python 3", file_refs=["src/app.py"])
        malformed = [dict(self.events[0]), {**self.events[1], "output_preview": "unknown output"}]
        with self.assertRaisesRegex(ValueError, "TESTS BESTANDEN"):
            record_solution(self.root, malformed, run_id="run-1", title="Fix", summary="Fixed",
                            valid_for="Python 3", file_refs=["src/app.py"])

    def test_duplicate_references_are_removed_and_records_are_workspace_local(self):
        row = record_solution(
            self.root, self.events, run_id="run-1", title="Parser fix", summary="Fixed",
            valid_for="Python 3", file_refs=["src/app.py", "src/app.py"],
        )
        self.assertEqual(list(row["file_hashes"]), ["src/app.py"])
        self.assertEqual(list_solutions(self.root / "src"), [])


if __name__ == "__main__":
    unittest.main()
