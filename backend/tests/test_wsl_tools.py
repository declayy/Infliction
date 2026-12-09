from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class WSLToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ws = SimpleNamespace(root=str(self.root), resolve=self._resolve)
        self.context = SimpleNamespace(cancel_event=None)

    def tearDown(self):
        self.temp.cleanup()

    def _resolve(self, value):
        from tools import Workspace

        return Workspace(self.root).resolve(value)

    def call_tool(self, **args):
        from wsl_tools import wsl_tool

        return wsl_tool(self.ws, context=self.context, **args)

    @staticmethod
    def _result(stdout="", *, exit_code=0, status="completed", stderr=""):
        return {
            "status": status, "exit_code": exit_code, "stdout": stdout,
            "stderr": stderr, "stdout_truncated": False,
            "stderr_truncated": False, "stdout_path": "out.log",
            "stderr_path": "err.log", "stdout_bytes": len(stdout.encode()),
            "stderr_bytes": len(stderr.encode()),
        }

    def test_listing_decodes_utf16le_and_returns_registered_distros(self):
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", return_value=self._result("Ubuntu-24.04\r\nDebian\r\n")
        ) as capture:
            ok, result = self.call_tool(action="list")
        self.assertTrue(ok, result)
        self.assertEqual(json.loads(result)["distributions"], ["Ubuntu-24.04", "Debian"])
        self.assertEqual(capture.call_args.args[0], ["wsl.exe", "--list", "--quiet"])
        self.assertEqual(capture.call_args.kwargs["output_encoding"], {
            "stdout": "auto", "stderr": "auto",
        })

    def test_missing_wsl_is_reported_without_installing_or_launching_anything(self):
        with patch("wsl_tools._wsl_executable", return_value=None):
            ok, result = self.call_tool(action="list")
        self.assertFalse(ok)
        self.assertIn("wurde nicht gefunden", result.casefold())
        self.assertIn("wsl.exe --install", result)

    def test_unknown_distribution_is_rejected_before_it_reaches_wsl(self):
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", return_value=self._result("Ubuntu\n")
        ) as capture:
            ok, result = self.call_tool(action="inspect", distro="not-installed")
        self.assertFalse(ok)
        self.assertIn("nicht installiert", result.casefold())
        self.assertEqual(capture.call_count, 1)

    def test_inspect_runs_fixed_read_only_probe_in_the_selected_distribution(self):
        responses = [self._result("Ubuntu\n"), self._result("INFLECTION_WSL_INFO\nLinux x86_64\n")]
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture:
            ok, result = self.call_tool(action="inspect", distro="Ubuntu")
        self.assertTrue(ok, result)
        self.assertIn("Linux x86_64", json.loads(result)["output"])
        invocation = capture.call_args_list[1]
        self.assertEqual(invocation.args[0][:6], [
            "wsl.exe", "--distribution", "Ubuntu", "--exec", "sh", "-c",
        ])
        self.assertIn("/etc/os-release", invocation.args[0][6])

    def test_path_conversion_uses_wslpath_argv_and_preserves_spaces(self):
        responses = [self._result("Ubuntu\n"), self._result("/mnt/c/Users/test/Project Space\n")]
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture:
            ok, result = self.call_tool(
                action="path_to_linux", distro="Ubuntu",
                path=r"C:\Users\test\Project Space",
            )
        self.assertTrue(ok, result)
        self.assertEqual(json.loads(result)["translated_path"], "/mnt/c/Users/test/Project Space")
        self.assertEqual(capture.call_args_list[1].args[0], [
            "wsl.exe", "--distribution", "Ubuntu", "--exec", "wslpath", "-a", "-u",
            r"C:\Users\test\Project Space",
        ])

    def test_path_to_windows_requires_absolute_linux_path(self):
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", return_value=self._result("Ubuntu\n")
        ) as capture:
            ok, result = self.call_tool(action="path_to_windows", distro="Ubuntu", path="relative/file")
        self.assertFalse(ok)
        self.assertIn("absolute", result.casefold())
        self.assertEqual(capture.call_count, 0)

    def test_path_to_windows_uses_wslpath_for_absolute_linux_paths(self):
        responses = [self._result("Ubuntu\n"), self._result("\\\\wsl.localhost\\Ubuntu\\home\\dev\n")]
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture:
            ok, result = self.call_tool(
                action="path_to_windows", distro="Ubuntu", path="/home/dev",
            )
        self.assertTrue(ok, result)
        payload = json.loads(result)
        self.assertEqual(payload["translated_path"], "\\\\wsl.localhost\\Ubuntu\\home\\dev")
        self.assertEqual(capture.call_args_list[1].args[0], [
            "wsl.exe", "--distribution", "Ubuntu", "--exec", "wslpath", "-a", "-w", "/home/dev",
        ])

    def test_run_requires_owner_approval_before_path_conversion_or_command(self):
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", return_value=self._result("Ubuntu\n")
        ) as capture, patch("lab_approval.APPROVALS.request", return_value=False) as approval:
            ok, result = self.call_tool(
                action="run", distro="Ubuntu", cwd=".", command="uname -a",
            )
        self.assertFalse(ok)
        self.assertIn("abgelehnt", result.casefold())
        self.assertEqual(capture.call_count, 1)
        self.assertEqual(approval.call_args.kwargs["capabilities"], ["wsl_command"])
        self.assertIn("uname -a", approval.call_args.kwargs["resource"])

    def test_run_uses_workspace_cwd_and_executes_exact_command_after_approval(self):
        work = self.root / "Project Space"
        work.mkdir()
        responses = [
            self._result("Ubuntu\n"),
            self._result("/mnt/c/Project Space\n"),
            self._result("linux-ok\n"),
        ]
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture, patch("lab_approval.APPROVALS.request", return_value=True):
            ok, result = self.call_tool(
                action="run", distro="Ubuntu", cwd="Project Space",
                shell="bash", command="printf '%s\\n' linux-ok", timeout=17,
            )
        self.assertTrue(ok, result)
        payload = json.loads(result)
        self.assertEqual(payload["stdout"], "linux-ok\n")
        self.assertEqual(payload["stdout_artifact"], "out.log")
        self.assertFalse(payload["stdout_truncated"])
        invocation = capture.call_args_list[2]
        self.assertEqual(invocation.args[0][:6], [
            "wsl.exe", "--distribution", "Ubuntu", "--exec", "bash", "-lc",
        ])
        self.assertEqual(
            invocation.args[0][6],
            "cd -- '/mnt/c/Project Space' &&\nprintf '%s\\n' linux-ok",
        )
        self.assertEqual(invocation.kwargs["timeout"], 17)
        self.assertIs(invocation.kwargs["cancel_event"], self.context.cancel_event)

    def test_workspace_escape_and_malformed_commands_are_rejected(self):
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", return_value=self._result("Ubuntu\n")
        ) as capture:
            ok, result = self.call_tool(
                action="run", distro="Ubuntu", cwd="..", command="echo hi",
            )
        self.assertFalse(ok)
        self.assertEqual(capture.call_count, 0)
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", return_value=self._result("Ubuntu\n")
        ) as capture:
            ok, result = self.call_tool(action="run", distro="Ubuntu", command="\x00bad")
        self.assertFalse(ok)
        self.assertIn("command", result.casefold())
        self.assertEqual(capture.call_count, 0)

    def test_run_preserves_nonzero_and_timeout_status(self):
        work = self.root / "project"
        work.mkdir()
        responses = [
            self._result("Ubuntu\n"),
            self._result("/mnt/c/project\n"),
            self._result("partial", status="timeout", exit_code=-1, stderr="deadline"),
        ]
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ), patch("lab_approval.APPROVALS.request", return_value=True):
            ok, result = self.call_tool(action="run", distro="Ubuntu", cwd="project", command="sleep 10")
        self.assertFalse(ok)
        payload = json.loads(result)
        self.assertEqual(payload["status"], "timeout")
        self.assertEqual(payload["stdout"], "partial")
        self.assertEqual(payload["stderr"], "deadline")

    def test_run_preserves_nonzero_exit_and_supports_sh(self):
        work = self.root / "project"
        work.mkdir()
        responses = [
            self._result("Ubuntu\n"), self._result("/mnt/c/project\n"),
            self._result("failure\n", exit_code=7, stderr="details\n"),
        ]
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture, patch("lab_approval.APPROVALS.request", return_value=True):
            ok, result = self.call_tool(
                action="run", distro="Ubuntu", cwd="project", command="false", shell="sh",
            )
        self.assertFalse(ok)
        payload = json.loads(result)
        self.assertEqual(payload["exit_code"], 7)
        self.assertEqual(payload["stderr"], "details\n")
        self.assertEqual(capture.call_args_list[2].args[0][4:6], ["sh", "-c"])

    def test_run_preserves_cancelled_status_and_cancel_event(self):
        work = self.root / "project"
        work.mkdir()
        responses = [
            self._result("Ubuntu\n"), self._result("/mnt/c/project\n"),
            self._result("partial", status="cancelled", exit_code=-1),
        ]
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture, patch("lab_approval.APPROVALS.request", return_value=True):
            ok, result = self.call_tool(action="run", distro="Ubuntu", cwd="project", command="sleep 10")
        self.assertFalse(ok)
        self.assertEqual(json.loads(result)["status"], "cancelled")
        self.assertIs(capture.call_args_list[2].kwargs["cancel_event"], self.context.cancel_event)

    def test_cancellation_before_approval_does_not_launch_distro_command(self):
        import threading

        self.context.cancel_event = threading.Event()
        self.context.cancel_event.set()
        with patch("wsl_tools._wsl_executable", return_value="wsl.exe"), patch(
            "platform_tools._run_shell_capture", return_value=self._result("Ubuntu\n")
        ) as capture, patch("lab_approval.APPROVALS.request") as approval:
            ok, result = self.call_tool(action="run", distro="Ubuntu", command="echo hi")
        self.assertFalse(ok)
        self.assertIn("abgebrochen", result.casefold())
        self.assertEqual(capture.call_count, 1)
        approval.assert_not_called()

    def test_route_policy_catalog_and_intents_are_connected(self):
        from agent import Agent
        from analysis_policy import MUTATING_TOOLS, is_mutating_call
        from tools import CONTEXT_TOOLS, TOOL_FUNCS, TOOL_SCHEMAS, tool_catalog_entries
        from build_exe import HIDDEN

        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item["function"]["name"] == "wsl_tool")
        self.assertIn("path_to_linux", schema["parameters"]["properties"]["action"]["enum"])
        self.assertIn("wsl_tool", CONTEXT_TOOLS)
        self.assertIn("wsl_tool", TOOL_FUNCS)
        self.assertIn("wsl_tools", HIDDEN)
        self.assertIn("wsl_tool", MUTATING_TOOLS)
        self.assertFalse(is_mutating_call("wsl_tool", {"action": "list"}))
        self.assertFalse(is_mutating_call("wsl_tool", {"action": "path_to_linux"}))
        self.assertTrue(is_mutating_call("wsl_tool", {"action": "run"}))
        catalog = {row["name"]: row for row in tool_catalog_entries()}
        self.assertEqual(catalog["wsl_tool"]["group"], "plattform")
        agent = Agent(None, None, "test", reflections=False)
        for prompt in ("Run the tests in WSL using Ubuntu", "Fuehre den Build in WSL aus"):
            with self.subTest(prompt=prompt):
                names = {item["function"]["name"] for item in agent._tools_for_task(prompt)}
                self.assertIn("wsl_tool", names)

    def test_capture_helper_decodes_utf16le_without_changing_default_utf8(self):
        from platform_tools import _run_shell_capture
        from tools import Workspace

        script = (
            "import sys; "
            "sys.stdout.buffer.write('Ubuntu\\r\\n'.encode('utf-16le')); "
            "sys.stderr.buffer.write('warning\\n'.encode('utf-8'))"
        )
        script = script.replace(
            "sys.stderr.buffer.write('warning\\n'.encode('utf-8'))",
            "sys.stderr.buffer.write('Warnung für WSL\\n'.encode('cp1252'))",
        )
        ok = _run_shell_capture(
            [sys.executable, "-c", script], ws=Workspace(self.root), cwd=self.root,
            timeout=10, input_text=None, cancel_event=None, env=None,
            output_encoding={"stdout": "auto", "stderr": "auto"},
        )
        self.assertEqual(ok["stdout"], "Ubuntu")
        self.assertEqual(ok["stderr"], "Warnung für WSL")


if __name__ == "__main__":
    unittest.main()
