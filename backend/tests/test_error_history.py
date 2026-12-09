import unittest

from error_history import collect_error_history, classify_error_event


class ErrorHistoryTests(unittest.TestCase):
    def test_classifies_failed_tool_event_and_captures_reproduction_fields(self):
        event = {
            "run_id": "run-1", "step_id": "run-1:tool-2", "task_id": "task-1",
            "event": "tool_finished", "tool_name": "reverse_toolkit", "status": "failed",
            "output_preview": "Tool call timeout after 120 seconds",
            "environment": '{"platform":"Windows","python":"3.13"}',
            "arguments": '{"action":"decompile","path":"sample.dll"}',
        }

        row = classify_error_event(event)

        self.assertEqual(row["category"], "timeout")
        self.assertEqual(row["cause_status"], "unassessed")
        self.assertEqual(row["environment"]["platform"], "Windows")
        self.assertEqual(row["reproduction_context"]["arguments"], event["arguments"])
        self.assertEqual(len(row["signature"]), 16)

    def test_collection_ignores_success_and_attaches_latest_assessment(self):
        events = [
            {"run_id": "run", "event": "tool_finished", "step_id": "ok", "status": "completed", "ok": True},
            {"run_id": "run", "event": "tool_finished", "step_id": "bad", "status": "failed", "tool_name": "read_json", "output_preview": "JSON path root is not an array"},
            {"run_id": "run", "event": "error_assessment", "step_id": "bad", "cause_status": "hypothesis", "root_cause": "Wrong JSON root assumption", "reproduction": "Read the object using JSON path '$'"},
            {"run_id": "run", "event": "error_assessment", "step_id": "bad", "cause_status": "confirmed", "root_cause": "The result is an object, not an array", "reproduction": "Run read_json with a field path"},
        ]

        rows = collect_error_history(events)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["category"], "data_format")
        self.assertEqual(rows[0]["cause_status"], "confirmed")
        self.assertEqual(rows[0]["root_cause"], "The result is an object, not an array")
        self.assertEqual(rows[0]["reproduction"], "Run read_json with a field path")

    def test_search_filters_category_and_query_and_bounds_results(self):
        events = [
            {"run_id": "a", "event": "agent_error", "text": "provider timeout"},
            {"run_id": "b", "event": "tool_finished", "status": "failed", "tool_name": "read_json", "output_preview": "malformed JSON"},
            {"run_id": "c", "event": "run_finished", "status": "failed", "detail": "Unknown exception"},
        ]

        rows = collect_error_history(events, category="timeout", query="provider", limit=1)

        self.assertEqual([row["run_id"] for row in rows], ["a"])


if __name__ == "__main__":
    unittest.main()
