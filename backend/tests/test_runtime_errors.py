import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime_errors import format_runtime_failure_context


class RuntimeFailureContextTests(unittest.TestCase):
    def test_python_traceback_context_has_exception_and_workspace_relative_location(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp, "src", "app.py")
            source.parent.mkdir()
            output = (
                'Traceback (most recent call last):\n'
                f'  File "{source}", line 14, in <module>\n'
                '    raise ValueError("bad input")\n'
                'ValueError: bad input\n'
            )
            rendered = format_runtime_failure_context(
                system="python", action="test", workspace_root=temp, cwd=temp,
                executable="python.exe", arguments=["python.exe", "-m", "pytest"],
                exit_code=1, timeout=180, elapsed_seconds=1.25, output=output,
                input_context={"path": "tests", "profile": "default"},
            )

        record = json.loads(rendered.split(": ", 1)[1])
        self.assertEqual(record["schema"], "infliction.runtime-error.v1")
        self.assertEqual(record["outcome"], "exit")
        self.assertEqual(record["exception"], {"type": "ValueError", "message": "bad input"})
        self.assertEqual(record["locations"][0]["path"], "src/app.py")
        self.assertEqual(record["locations"][0]["line"], 14)
        self.assertEqual(record["inputs"], {"path": "tests", "profile": "default"})
        self.assertEqual(record["exit_code"], 1)

    def test_node_stack_and_dotnet_stack_locations_are_parsed(self):
        with tempfile.TemporaryDirectory() as temp:
            node_file = Path(temp, "src", "app.js")
            dotnet_file = Path(temp, "src", "Program.cs")
            output = (
                "TypeError: cannot read property\n"
                f"    at run ({node_file}:7:9)\n"
                "Unhandled exception. System.InvalidOperationException: invalid state\n"
                f"   at App.Main() in {dotnet_file}:line 23\n"
            )
            rendered = format_runtime_failure_context(
                system="dotnet", action="build", workspace_root=temp, cwd=temp,
                executable="dotnet.exe", arguments=["dotnet", "build"],
                exit_code=1, timeout=300, elapsed_seconds=2, output=output,
            )

        record = json.loads(rendered.split(": ", 1)[1])
        self.assertEqual(record["exception"]["type"], "System.InvalidOperationException")
        self.assertEqual(
            [(item["path"], item["line"]) for item in record["locations"]],
            [("src/app.js", 7), ("src/Program.cs", 23)],
        )

    def test_secret_arguments_are_redacted_and_environment_values_are_not_collected(self):
        rendered = format_runtime_failure_context(
            system="node", action="test", workspace_root=".", cwd=".",
            executable="node.exe",
            arguments=["node", "script.js", "--api-token", "very-secret", "PASSWORD=also-secret", "--run", "app --token inline-secret"],
            exit_code=1, timeout=60, elapsed_seconds=0.5,
            output="Error: failed",
        )
        record = json.loads(rendered.split(": ", 1)[1])
        serialized = json.dumps(record)
        self.assertNotIn("very-secret", serialized)
        self.assertNotIn("also-secret", serialized)
        self.assertNotIn("inline-secret", serialized)
        self.assertEqual(record["command"]["arguments"][3], "<redacted>")
        self.assertEqual(record["command"]["arguments"][4], "PASSWORD=<redacted>")
        self.assertNotIn("variables", record["host_environment"])

    def test_oversized_runtime_context_stays_valid_json_and_within_budget(self):
        rendered = format_runtime_failure_context(
            system="cmake", action="build", workspace_root=".", cwd=".",
            executable="cmake.exe", arguments=["x" * 500 for _ in range(64)],
            exit_code=1, timeout=300, elapsed_seconds=3,
            output=("RuntimeError: failed\n" + "File \"" + ("a" * 400) + "\", line 8\n") * 80,
            input_context={"build_flags": ["y" * 1000 for _ in range(64)]},
        )
        record = json.loads(rendered.split(": ", 1)[1])
        self.assertEqual(record["schema"], "infliction.runtime-error.v1")
        self.assertLessEqual(len(rendered), 12000)
        self.assertIn("omitted", record["inputs"].get("note", ""))

    def test_timeout_and_truncated_context_are_explicit(self):
        rendered = format_runtime_failure_context(
            system="python", action="test", workspace_root=".", cwd=".",
            executable="python.exe", arguments=["python", "-m", "pytest"],
            exit_code=None, timeout=180, elapsed_seconds=180.0,
            output="Traceback (most recent call last):\n" + ("x" * 40000),
            outcome="timeout", output_truncated=True,
        )
        record = json.loads(rendered.split(": ", 1)[1])
        self.assertEqual(record["outcome"], "timeout")
        self.assertTrue(record["output_truncated"])
        self.assertEqual(record["timeout_seconds"], 180)
        self.assertLessEqual(len(rendered), 12000)


    def test_unittest_failure_includes_structured_runtime_context(self):
        from tools import Workspace, run_tests
        from unittest.mock import patch
        import subprocess

        with tempfile.TemporaryDirectory() as temp:
            tests = Path(temp, "tests")
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            source = tests / "test_sample.py"
            source.write_text("def test_sample(): pass\n", encoding="utf-8")
            output = (
                "Traceback (most recent call last):\n"
                f'  File "{source}", line 6, in test_sample\n'
                "RuntimeError: sample failed\n"
            )
            failed = subprocess.CompletedProcess(args=[], returncode=1, stdout=output, stderr="")
            with patch("tools._run_subprocess_cancellable", return_value=failed):
                ok, rendered = run_tests(Workspace(temp))

        self.assertFalse(ok)
        self.assertIn("RUNTIME_FAILURE_CONTEXT: ", rendered)
        record = json.loads(rendered.split("RUNTIME_FAILURE_CONTEXT: ", 1)[1])
        self.assertEqual(record["runner"]["action"], "unittest")
        self.assertEqual(record["exception"]["type"], "RuntimeError")
        self.assertEqual(record["locations"][0]["path"], "tests/test_sample.py")

    def test_project_check_failure_appends_context_with_source_location(self):
        from tools import Workspace, run_project_check
        from unittest.mock import patch
        import subprocess

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp, "tests", "test_app.py")
            source.parent.mkdir()
            output = (
                "Traceback (most recent call last):\n"
                f'  File "{source}", line 8, in test_app\n'
                "ValueError: broken behavior\n"
            )
            failed = subprocess.CompletedProcess(
                args=[], returncode=1, stdout=output, stderr="",
            )
            with patch("tools._run_subprocess_cancellable", return_value=failed):
                ok, rendered = run_project_check(Workspace(temp), "python", "test")

        self.assertFalse(ok)
        self.assertIn("PROJECT CHECK FAILED: python test", rendered)
        self.assertIn("RUNTIME_FAILURE_CONTEXT: ", rendered)
        record = json.loads(rendered.split("RUNTIME_FAILURE_CONTEXT: ", 1)[1])
        self.assertEqual(record["exception"]["type"], "ValueError")
        self.assertEqual(record["locations"][0]["path"], "tests/test_app.py")
        self.assertEqual(record["locations"][0]["line"], 8)
        self.assertEqual(record["inputs"]["path"], ".")



class RuntimeExecutionToolTests(unittest.TestCase):
    def test_shell_failure_includes_structured_runtime_context(self):
        from platform_tools import shell_tool
        from tools import Workspace

        with tempfile.TemporaryDirectory() as temp:
            ok, rendered = shell_tool(
                Workspace(temp),
                argv=[sys.executable, "-c", "raise RuntimeError('shell-crash')"],
            )

        self.assertFalse(ok)
        self.assertIn("RUNTIME_FAILURE_CONTEXT: ", rendered)
        record = json.loads(rendered.split("RUNTIME_FAILURE_CONTEXT: ", 1)[1])
        self.assertEqual(record["outcome"], "exit")
        self.assertEqual(record["runner"]["system"], "python")
        self.assertEqual(record["exception"]["type"], "RuntimeError")

    def test_finished_background_process_output_includes_runtime_context(self):
        import time
        import platform_tools
        from platform_tools import process_tool
        from tools import Workspace

        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            state_path = Path(temp, "global", "owned_processes.json")
            with unittest.mock.patch("platform_tools._owned_processes_path", return_value=state_path):
                ok, started = process_tool(
                    workspace, action="start",
                    argv=[sys.executable, "-c", "raise RuntimeError('background-crash')"],
                )
                self.assertTrue(ok, started)
                process_id = started.split()[1]
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    record = platform_tools._load_owned_processes().get(process_id, {})
                    if record.get("exit_code") == 1:
                        break
                    time.sleep(0.05)
                self.assertEqual(record.get("exit_code"), 1)
                ok, rendered = process_tool(workspace, action="output", process_id=process_id)

        self.assertTrue(ok, rendered)
        self.assertIn("RUNTIME_FAILURE_CONTEXT: ", rendered)
        context = rendered.split("RUNTIME_FAILURE_CONTEXT: ", 1)[1]
        record = json.loads(context)
        self.assertEqual(record["exception"]["type"], "RuntimeError")
        self.assertEqual(record["inputs"]["process_id"], process_id)



if __name__ == "__main__":
    unittest.main()
