from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tool_result_contract import normalize_tool_result


class ToolResultContractTests(unittest.TestCase):
    def test_success_preserves_text_as_normalized_data(self):
        result = normalize_tool_result("read_file", True, "file contents")

        self.assertEqual(result, {
            "status": "succeeded", "data": "file contents", "error": None,
        })

    def test_structured_error_preserves_code_retryability_and_diagnostics(self):
        output = json.dumps({
            "success": False, "error_code": "target_unavailable",
            "error": "No app is open", "retryable": False,
            "details": {"operation": "list_procedures"},
        })

        result = normalize_tool_result("mcp__rea__list_procedures", False, output)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"]["code"], "TARGET_UNAVAILABLE")
        self.assertEqual(result["error"]["cause"], "No app is open")
        self.assertIs(result["error"]["retryable"], False)
        self.assertEqual(
            result["error"]["diagnostics"]["details"]["operation"],
            "list_procedures",
        )

    def test_nested_mcp_envelope_is_parsed_without_losing_error_fields(self):
        output = (
            'MCP-Aufruf fehlgeschlagen: McpError: MCP-Tool meldet Fehler: '
            '{"error":{"code":"invalid_input","message":"bad schema",'
            '"retryable":false,"remediation":{"action":"inspect schema"}}}'
        )

        error = normalize_tool_result("mcp__rea__inspect", False, output)["error"]

        self.assertEqual(error["code"], "INVALID_INPUT")
        self.assertEqual(error["cause"], "bad schema")
        self.assertIs(error["retryable"], False)
        self.assertEqual(error["diagnostics"]["remediation"]["action"], "inspect schema")

    def test_known_transient_failure_is_retryable(self):
        error = normalize_tool_result(
            "web_fetch", False, "Request timed out while contacting the server",
        )["error"]

        self.assertEqual(error["code"], "TOOL_TIMEOUT")
        self.assertIs(error["retryable"], True)

    def test_argument_validation_error_containing_timeout_is_not_retryable(self):
        error = normalize_tool_result(
            "run_tests", False,
            "Invalid argument: timeout must be an integer between 1 and 180 seconds",
        )["error"]

        self.assertEqual(error["code"], "TOOL_REJECTED")
        self.assertIs(error["retryable"], False)

    def test_negated_timeout_is_not_classified_as_transient(self):
        error = normalize_tool_result(
            "run_tests", False, "The operation did not time out; validation failed",
        )["error"]

        self.assertEqual(error["code"], "TOOL_FAILED")
        self.assertIsNone(error["retryable"])

    def test_unknown_failure_does_not_guess_retryability(self):
        error = normalize_tool_result("read_json", False, "JSON path is not an array")["error"]

        self.assertEqual(error["code"], "TOOL_FAILED")
        self.assertIsNone(error["retryable"])
        self.assertEqual(error["cause"], "JSON path is not an array")


if __name__ == "__main__":
    unittest.main()
