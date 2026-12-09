import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import version_compatibility


class VersionCompatibilityTests(unittest.TestCase):
    def test_python_requirements_are_compared_to_installed_versions(self):
        result = version_compatibility.compare_requirements_text(
            "# direct dependencies\nhttpx>=0.27,<1\nfastapi==0.1\nmissing-package>=2\n",
            {"httpx": "0.28.1", "fastapi": "0.2"},
            source="requirements.txt",
        )
        self.assertEqual([item["status"] for item in result], ["compatible", "incompatible", "missing"])
        self.assertEqual(result[1]["installed"], "0.2")

    def test_missing_optional_profile_is_partial_not_project_incompatible(self):
        rows = [
            {"status": "missing", "source_file": "backend/requirements-document-processing.txt"},
        ]
        self.assertEqual(version_compatibility._python_compatibility_status(rows, "compatible"), "partial")
        rows.append({"status": "missing", "source_file": "requirements.txt"})
        self.assertEqual(version_compatibility._python_compatibility_status(rows, "compatible"), "incompatible")

    def test_direct_url_requirement_verifies_the_pinned_vcs_commit(self):
        requirement = "tool @ git+https://example.test/team/tool.git@abc123def456"
        self.assertEqual(
            version_compatibility.check_direct_url_commit(requirement, "abc123def456"),
            "compatible",
        )
        self.assertEqual(
            version_compatibility.check_direct_url_commit(requirement, "def456abc123"),
            "incompatible",
        )

    def test_npm_lock_root_constraints_are_compared_with_package_manifest(self):
        manifest = {"dependencies": {"alpha": "^2.0.0", "beta": "~1.0.0"}}
        lock = {"lockfileVersion": 3, "packages": {"": {
            "dependencies": {"alpha": "^2.0.0", "beta": "^1.0.0"}
        }}}
        result = version_compatibility.compare_npm_lock_root(manifest, lock)
        self.assertEqual(result[0]["status"], "compatible")
        self.assertEqual(result[1]["status"], "incompatible")

    def test_agent_tool_is_registered_for_read_only_workspace_check(self):
        from build_exe import HIDDEN
        from tools import TOOL_FUNCS, TOOL_SCHEMAS

        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item["function"]["name"] == "version_compatibility")
        self.assertEqual(schema["parameters"]["properties"], {})
        self.assertIn("version_compatibility", TOOL_FUNCS)
        self.assertIn("version_compatibility", HIDDEN)
        self.assertIn("packaging.requirements", HIDDEN)

    def test_tool_dispatch_passes_the_selected_workspace_without_mutation(self):
        from tools import TOOL_FUNCS, Workspace

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "version_compatibility.check_workspace_versions", return_value='{"success":true}'
        ) as check:
            workspace = Workspace(temp_dir)
            result = TOOL_FUNCS["version_compatibility"](workspace)
            self.assertEqual(json.loads(result), {"success": True})
            check.assert_called_once_with(workspace)
            self.assertEqual(list(Path(temp_dir).iterdir()), [])

    def test_tool_output_stays_valid_json_when_environment_report_is_large(self):
        from tools import MAX_TOOL_RESULT, Workspace, run_tool

        python_report = {
            "status": "incompatible",
            "scope": "host_python",
            "requirements": [{"name": f"package-{index}", "required": "==1.0",
                               "installed": "2.0", "source_file": "requirements.txt",
                               "line": index, "status": "incompatible"}
                              for index in range(200)],
            "requirement_count": 200,
            "pip_check": {"status": "conflicts", "issue_count": 100,
                          "issues": ["dependency conflict " + ("x" * 500) for _ in range(100)]},
        }
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch("version_compatibility._python_report", return_value=python_report), \
                patch("version_compatibility._node_roots", return_value=[]):
            ok, output = run_tool(Workspace(temp_dir), "version_compatibility", {})

        self.assertTrue(ok)
        result = json.loads(output)
        self.assertLess(len(output), MAX_TOOL_RESULT)
        self.assertTrue(result["details_truncated"])
        self.assertGreater(result["python"]["requirements_omitted"], 0)
        self.assertGreater(result["python"]["pip_check"]["issues_omitted"], 0)


if __name__ == "__main__":
    unittest.main()
