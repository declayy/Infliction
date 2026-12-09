"""Read-only policy regressions for the Agent REA boundary."""
import json
import unittest

try:
    from backend.runtime_analysis import runtime_analyze
except ModuleNotFoundError:
    from runtime_analysis import runtime_analyze


class TestAgentReflection(unittest.TestCase):
    def test_mutating_runtime_actions_are_rejected_by_the_manifest(self):
        for action in ("write", "inject", "debugger_attach"):
            with self.subTest(action=action):
                result = json.loads(runtime_analyze(action))
                self.assertFalse(result["success"])
                self.assertEqual(result["error_code"], "CAPABILITY_DISABLED")

    def test_valid_capability_action_reports_read_only_contract(self):
        result = runtime_analyze("capabilities")
        self.assertIn("read-only", result)
        self.assertIn("write", result)
        self.assertIn("keinen unlock-pfad", result.casefold())


if __name__ == "__main__":
    unittest.main()
