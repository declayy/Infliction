import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rea_target_scope import REATargetGrants
from tools import runtime_analyze_tool


class ReaTargetScopeTests(unittest.TestCase):
    def setUp(self):
        self.grants = REATargetGrants()
        self.identity = {
            "pid": 4200,
            "name": "study-process-renamed.exe",
            "path": r"C:\Study\agent.exe",
            "started_at": "1000000",
        }

    def test_grant_is_bound_to_pid_path_and_start_time_not_process_name(self):
        self.grants.approve(self.identity)

        renamed = {**self.identity, "name": "another-display-name.exe"}
        self.assertTrue(self.grants.is_approved(renamed))
        self.assertFalse(self.grants.is_approved({**renamed, "pid": 4201}))
        self.assertFalse(self.grants.is_approved({**renamed, "path": r"C:\Study\other.exe"}))
        self.assertFalse(self.grants.is_approved({**renamed, "started_at": "1000001"}))

    def test_runtime_analysis_waits_for_user_approval_once_per_process_identity(self):
        from runtime_analysis import process_identity

        with patch("runtime_analysis.process_identity", return_value=self.identity), \
                patch("runtime_analysis.runtime_analyze", return_value="analysis") as analyze, \
                patch("lab_approval.APPROVALS.request", return_value=True) as request, \
                patch("tools.REA_TARGET_GRANTS", self.grants, create=True):
            first = runtime_analyze_tool("modules", target="study-process.exe")
            second = runtime_analyze_tool("regions", target="study-process-renamed.exe")

        self.assertEqual(first, "analysis")
        self.assertEqual(second, "analysis")
        request.assert_called_once_with(
            pid=4200,
            process_name="study-process-renamed.exe · C:\\Study\\agent.exe",
            capabilities=["REA-Lesezugriff"],
        )
        self.assertEqual(analyze.call_count, 2)
        self.assertEqual(analyze.call_args.kwargs["target"], 4200)

    def test_denied_target_is_never_analyzed(self):
        with patch("runtime_analysis.process_identity", return_value=self.identity), \
                patch("runtime_analysis.runtime_analyze") as analyze, \
                patch("lab_approval.APPROVALS.request", return_value=False):
            result = json.loads(runtime_analyze_tool("modules", target=4200))

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "REA_TARGET_NOT_APPROVED")
        self.assertEqual(result["host_effect"], "not_started")
        analyze.assert_not_called()

    def test_pid_reuse_between_prompt_and_analysis_cannot_reuse_grant(self):
        replaced = {**self.identity, "started_at": "2000000"}
        with patch("runtime_analysis.process_identity", side_effect=[self.identity, replaced]), \
                patch("runtime_analysis.runtime_analyze") as analyze, \
                patch("lab_approval.APPROVALS.request", return_value=True):
            result = runtime_analyze_tool("modules", target=4200)

        self.assertIn('"error_code": "REA_TARGET_CHANGED"', result)
        self.assertIn('"host_effect": "not_started"', result)
        analyze.assert_not_called()


if __name__ == "__main__":
    unittest.main()
