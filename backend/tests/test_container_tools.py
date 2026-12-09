from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


MODULE_AVAILABLE = importlib.util.find_spec("container_tools") is not None


class ContainerToolTests(unittest.TestCase):
    def test_container_tool_module_is_registered_in_the_project(self):
        self.assertTrue(MODULE_AVAILABLE, "container_tools.py has not been implemented")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ws = SimpleNamespace(root=str(self.root), resolve=self._resolve)
        self.project = self.root / "Project Space"
        self.project.mkdir()
        (self.project / "source.txt").write_text("hello", encoding="utf-8")
        self.runtime_target_patch = patch(
            "container_tools._resolve_runtime_target",
            return_value={
                "endpoint": "npipe:////./pipe/docker_engine",
                "display": "npipe:////./pipe/docker_engine",
                "argv_prefix": ["--host", "npipe:////./pipe/docker_engine"],
            },
            create=True,
        )
        self.runtime_target_patch.start()
        self.addCleanup(self.runtime_target_patch.stop)

    def _resolve(self, value):
        from tools import Workspace

        return Workspace(self.root).resolve(value)

    def call_tool(self, **args):
        from container_tools import container_tool

        return container_tool(self.ws, **args)

    @staticmethod
    def _result(stdout="", *, exit_code=0, status="completed", stderr=""):
        return {
            "status": status, "exit_code": exit_code, "stdout": stdout,
            "stderr": stderr, "stdout_truncated": False,
            "stderr_truncated": False, "stdout_path": "out.log",
            "stderr_path": "err.log", "stdout_bytes": len(stdout.encode()),
            "stderr_bytes": len(stderr.encode()),
        }

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_missing_runtime_is_reported_without_installing_or_launching_anything(self):
        with patch("container_tools.shutil.which", return_value=None):
            ok, result = self.call_tool(action="list")
        self.assertFalse(ok)
        self.assertIn("Docker-/Podman-CLI", result)

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_images_uses_runtime_cli_and_does_not_require_mutation_approval(self):
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "platform_tools._run_shell_capture", return_value=self._result("python:3.13\nalpine:3.21\n")
        ) as capture, patch("container_tools._request_owner_approval") as approval:
            ok, result = self.call_tool(action="images")
        self.assertTrue(ok, result)
        self.assertEqual(json.loads(result)["images"], ["python:3.13", "alpine:3.21"])
        self.assertEqual(capture.call_args.args[0], ["docker.exe", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"])
        approval.assert_not_called()

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_run_requires_owner_approval_before_starting_container(self):
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "platform_tools._run_shell_capture"
        ) as capture, patch("container_tools._request_owner_approval", return_value=False) as approval:
            ok, result = self.call_tool(action="run", image="python:3.13", command=["python", "--version"])
        self.assertFalse(ok)
        self.assertIn("nicht freigegeben", result.casefold())
        self.assertEqual(approval.call_count, 1)
        capture.assert_not_called()

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_run_rejects_a_remote_docker_context_before_approval_or_execution(self):
        self.runtime_target_patch.stop()
        inspect_result = self._result(json.dumps([{
            "Endpoints": {"docker": {"Host": "ssh://builder@example.test"}}
        }]))
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch.dict(
            "os.environ", {"DOCKER_CONTEXT": "lab+remote", "DOCKER_HOST": "tcp://127.0.0.1:2375"}
        ), patch("container_tools._capture", return_value=inspect_result) as resolve_target, patch(
            "platform_tools._run_shell_capture"
        ) as capture, patch("container_tools._request_owner_approval") as approval:
            ok, result = self.call_tool(action="run", image="python:3.13", command=["python", "--version"])
        self.assertFalse(ok)
        self.assertIn("remote", result.casefold())
        self.assertEqual(resolve_target.call_count, 1)
        capture.assert_not_called()
        approval.assert_not_called()

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_run_approval_and_argv_pin_the_resolved_local_endpoint(self):
        endpoint = "tcp://127.0.0.1:2375"
        responses = [self._result("ok\n"), self._result()]
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "container_tools._resolve_runtime_target", return_value={
                "endpoint": endpoint, "display": endpoint, "argv_prefix": ["--host", endpoint],
            }
        ), patch("platform_tools._run_shell_capture", side_effect=responses) as capture, patch(
            "container_tools._request_owner_approval", return_value=True
        ) as approval:
            ok, result = self.call_tool(action="run", image="python:3.13", command=["python", "--version"])
        self.assertTrue(ok, result)
        argv = capture.call_args_list[0].args[0]
        self.assertEqual(argv[:4], ["docker.exe", "--host", endpoint, "run"])
        self.assertEqual(capture.call_args_list[1].args[0][:3], ["docker.exe", "--host", endpoint])
        self.assertIn(endpoint, approval.call_args.args[0])

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_podman_remote_ssh_target_is_rejected_unless_it_is_a_local_machine(self):
        from container_tools import _classify_runtime_endpoint

        with self.assertRaisesRegex(ValueError, "(?i)remote"):
            _classify_runtime_endpoint("podman", "ssh://user@192.0.2.44:2222/run/podman/podman.sock")
        with self.assertRaisesRegex(ValueError, "(?i)maschine"):
            _classify_runtime_endpoint("podman", "ssh://user@127.0.0.1:2222/run/podman/podman.sock")
        local_machine = _classify_runtime_endpoint(
            "podman", "ssh://core@127.0.0.1:53298/run/user/1000/podman/podman.sock",
            podman_machine=True,
        )
        self.assertIn("127.0.0.1:53298", local_machine)

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_non_loopback_tcp_and_credentialed_runtime_endpoints_are_rejected(self):
        from container_tools import _classify_runtime_endpoint

        for endpoint in (
            "tcp://192.0.2.10:2375", "https://user:secret@127.0.0.1:2376",
            "ssh://user@remote.example:22/run/podman/podman.sock",
            "unix://remotehost/run/docker.sock", "unix:relative.sock",
            "tcp://localhost:2375\x00tail",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                runtime = "docker" if endpoint.startswith(("tcp", "https", "unix")) else "podman"
                _classify_runtime_endpoint(runtime, endpoint)

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_docker_context_resolution_reads_and_pins_the_selected_local_host(self):
        self.runtime_target_patch.stop()
        from container_tools import _resolve_runtime_target

        context_result = self._result("desktop-linux\n")
        inspect_result = self._result(json.dumps([{
            "Endpoints": {"docker": {"Host": "npipe:////./pipe/docker_engine"}}
        }]))
        with patch.dict("os.environ", {"DOCKER_HOST": "", "DOCKER_CONTEXT": ""}), patch(
            "container_tools._capture", side_effect=[context_result, inspect_result]
        ) as capture:
            target = _resolve_runtime_target("docker", "docker.exe", self.ws, None)
        self.assertEqual(target["endpoint"], "npipe:////./pipe/docker_engine")
        self.assertEqual(target["argv_prefix"], ["--host", "npipe:////./pipe/docker_engine"])
        self.assertEqual(capture.call_args_list[1].args[1][-1], "desktop-linux")

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_docker_host_environment_remote_endpoint_is_rejected(self):
        self.runtime_target_patch.stop()
        from container_tools import _resolve_runtime_target

        with patch.dict("os.environ", {"DOCKER_HOST": "ssh://builder@example.test", "DOCKER_CONTEXT": ""}), patch(
            "container_tools._capture"
        ) as capture:
            with self.assertRaisesRegex(ValueError, "(?i)remote"):
                _resolve_runtime_target("docker", "docker.exe", self.ws, None)
        capture.assert_not_called()

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_podman_uses_and_pins_only_a_local_machine_connection(self):
        self.runtime_target_patch.stop()
        from container_tools import _resolve_runtime_target

        connection = {
            "Name": "podman-machine-default", "URI": "ssh://core@127.0.0.1:53298/run/user/1000/podman/podman.sock",
            "Identity": "C:/Users/test/.local/share/containers/podman/machine/machine",
            "IsMachine": True, "Default": True,
        }
        with patch.dict("os.environ", {"CONTAINER_HOST": "", "CONTAINER_CONNECTION": ""}), patch(
            "container_tools._capture", return_value=self._result(json.dumps([connection]))
        ):
            target = _resolve_runtime_target("podman", "podman.exe", self.ws, None)
        self.assertEqual(target["endpoint"], connection["URI"])
        self.assertEqual(target["argv_prefix"], ["--url", connection["URI"], "--identity", connection["Identity"]])
        self.assertIn("podman-machine-default", target["display"])

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_podman_configured_remote_connection_is_rejected(self):
        self.runtime_target_patch.stop()
        from container_tools import _resolve_runtime_target

        connection = {
            "Name": "customer-server", "URI": "ssh://analyst@192.0.2.44:2222/run/podman/podman.sock",
            "Identity": "C:/Users/test/.ssh/id_ed25519", "IsMachine": False, "Default": True,
        }
        with patch.dict("os.environ", {"CONTAINER_HOST": "", "CONTAINER_CONNECTION": ""}), patch(
            "container_tools._capture", return_value=self._result(json.dumps([connection]))
        ):
            with self.assertRaisesRegex(ValueError, "(?i)remote"):
                _resolve_runtime_target("podman", "podman.exe", self.ws, None)

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_podman_without_connections_is_pinned_to_native_local_mode_only_on_linux(self):
        self.runtime_target_patch.stop()
        from container_tools import _resolve_runtime_target

        with patch.dict("os.environ", {"CONTAINER_HOST": "", "CONTAINER_CONNECTION": ""}), patch(
            "container_tools._capture", return_value=self._result("[]")
        ), patch("container_tools.os.name", "posix"), patch("container_tools.sys.platform", "linux"):
            target = _resolve_runtime_target("podman", "podman", self.ws, None)
        self.assertEqual(target["argv_prefix"], ["--remote=false"])
        self.assertEqual(target["endpoint"], "direct local Podman engine")

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_runtime_child_environment_cannot_redirect_after_local_target_preflight(self):
        self.runtime_target_patch.stop()
        from container_tools import _runtime_environment

        with patch.dict("os.environ", {
            "DOCKER_HOST": "ssh://remote", "DOCKER_CONTEXT": "remote",
            "CONTAINER_HOST": "ssh://remote", "CONTAINER_CONNECTION": "remote",
            "PATH": os.environ.get("PATH", ""),
        }, clear=True):
            docker_env = _runtime_environment("docker")
            podman_env = _runtime_environment("podman")
        self.assertNotIn("DOCKER_HOST", docker_env)
        self.assertNotIn("DOCKER_CONTEXT", docker_env)
        self.assertIn("CONTAINER_HOST", docker_env)
        self.assertIn("CONTAINER_CONNECTION", docker_env)
        self.assertIn("DOCKER_HOST", podman_env)
        self.assertIn("DOCKER_CONTEXT", podman_env)
        self.assertNotIn("CONTAINER_HOST", podman_env)
        self.assertNotIn("CONTAINER_CONNECTION", podman_env)

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_run_uses_explicit_workspace_mount_and_safe_default_limits(self):
        responses = [self._result("Python 3.13.1\n"), self._result()]
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture, patch("container_tools._request_owner_approval", return_value=True) as approval:
            ok, result = self.call_tool(
                action="run", image="python:3.13", command=["python", "--version"],
                mounts=[{"source": "Project Space", "target": "/workspace", "mode": "ro"}],
                container_cwd="/workspace",
            )
        self.assertTrue(ok, result)
        self.assertIn("nicht als VM", json.loads(result)["isolation_note"])
        run_call = capture.call_args_list[0]
        argv = run_call.args[0]
        self.assertEqual(argv[0:4], ["docker.exe", "--host", "npipe:////./pipe/docker_engine", "run"])
        self.assertIn("--pull=never", argv)
        self.assertIn("--network=none", argv)
        self.assertIn("--memory=2048m", argv)
        self.assertIn("--memory-swap=2049m", argv)
        self.assertIn("--cpus=2", argv)
        self.assertIn("--pids-limit=256", argv)
        self.assertIn("--read-only", argv)
        self.assertIn("--tmpfs", argv)
        self.assertIn("/tmp:rw,nosuid,nodev,size=256m", argv)
        self.assertEqual(argv[argv.index("--workdir") + 1], "/workspace")
        self.assertIn("--cap-drop=ALL", argv)
        self.assertIn("--security-opt=no-new-privileges", argv)
        clean_env = [argv[index + 1] for index, value in enumerate(argv[:-1]) if value == "--env"]
        self.assertEqual(len(clean_env), 10)
        self.assertTrue(all(value.endswith("=") for value in clean_env))
        mount_arg = argv[argv.index("--mount") + 1]
        self.assertIn(str(self.project.resolve()), mount_arg)
        self.assertIn("dst=/workspace", mount_arg)
        self.assertIn("readonly", mount_arg)
        self.assertEqual(argv[-3:], ["python:3.13", "python", "--version"])
        approval_payload = approval.call_args.args[0]
        approval_json = json.loads(approval_payload)
        self.assertEqual(approval_json["mounts"][0]["source"], str(self.project.resolve()))
        self.assertEqual(approval_json["image"], "python:3.13")
        self.assertEqual(approval_json["network"], "none")
        self.assertEqual(approval_json["container_cwd"], "/workspace")
        self.assertEqual(approval_json["memory_swap_total_mb"], 2049)
        self.assertEqual(approval_json["proxy_env"], "standard proxy variables are explicitly empty")
        self.assertEqual(capture.call_count, 2)
        cleanup_argv = capture.call_args_list[1].args[0]
        self.assertEqual(cleanup_argv[cleanup_argv.index("rm"):cleanup_argv.index("rm") + 2], ["rm", "--force"])

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_mount_paths_cannot_escape_workspace(self):
        outside = Path(self.temp.name).parent / "outside-container-test"
        outside.mkdir(exist_ok=True)
        try:
            with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
                "container_tools._request_owner_approval"
            ) as approval, patch("platform_tools._run_shell_capture") as capture:
                ok, result = self.call_tool(
                    action="run", image="python:3.13", command=["python", "--version"],
                    mounts=[{"source": str(outside), "target": "/outside", "mode": "ro"}],
                )
            self.assertFalse(ok)
            self.assertIn("workspace", result.casefold())
            approval.assert_not_called()
            capture.assert_not_called()
        finally:
            outside.rmdir()

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_mount_spec_delimiters_and_container_destination_traversal_are_rejected(self):
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "container_tools._request_owner_approval", return_value=False
        ) as approval, patch("platform_tools._run_shell_capture") as capture:
            ok, result = self.call_tool(
                action="run", image="python:3.13", command=["python", "--version"],
                mounts=[{"source": "Project Space", "target": "/workspace/../root", "mode": "rw"}],
            )
        self.assertFalse(ok)
        self.assertIn("mount", result.casefold())
        approval.assert_not_called()
        capture.assert_not_called()

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_container_workdir_must_be_inside_an_explicit_mount(self):
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "container_tools._request_owner_approval"
        ) as approval, patch("platform_tools._run_shell_capture") as capture:
            ok, result = self.call_tool(
                action="run", image="python:3.13", command=["python", "--version"],
                mounts=[{"source": "Project Space", "target": "/workspace", "mode": "rw"}],
                container_cwd="/outside",
            )
        self.assertFalse(ok)
        self.assertIn("Mount", result)
        approval.assert_not_called()
        capture.assert_not_called()

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_command_too_large_for_complete_owner_approval_is_rejected(self):
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "container_tools._request_owner_approval", return_value=False
        ) as approval, patch("platform_tools._run_shell_capture") as capture:
            ok, result = self.call_tool(
                action="run", image="python:3.13", command=["x" * 700, "y" * 700, "z" * 700],
            )
        self.assertFalse(ok)
        self.assertIn("2000", result)
        approval.assert_not_called()
        capture.assert_not_called()

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_empty_container_program_is_rejected_before_approval(self):
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "container_tools._request_owner_approval", return_value=False
        ) as approval, patch("platform_tools._run_shell_capture") as capture:
            ok, result = self.call_tool(action="run", image="python:3.13", command=[""])
        self.assertFalse(ok)
        self.assertIn("command", result.casefold())
        approval.assert_not_called()
        capture.assert_not_called()

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_network_and_writable_root_are_explicit_and_visible_in_approval(self):
        responses = [self._result("done\n"), self._result()]
        with patch("container_tools.shutil.which", side_effect=lambda name: "podman.exe" if name == "podman" else None), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture, patch("container_tools._request_owner_approval", return_value=True) as approval:
            ok, result = self.call_tool(
                action="run", runtime="podman", image="localhost/dev:latest",
                command=["sh", "-lc", "make test"], network="bridge", read_only=False,
                mounts=[{"source": "Project Space", "target": "/workspace", "mode": "ro"}],
                container_cwd="/workspace",
            )
        self.assertTrue(ok, result)
        argv = capture.call_args_list[0].args[0]
        self.assertIn("--network=bridge", argv)
        self.assertNotIn("--read-only", argv)
        self.assertIn("--pull=never", argv)
        self.assertIn("--http-proxy=false", argv)
        self.assertIn("localhost/dev:latest", argv)
        mount_spec = argv[argv.index("--mount") + 1]
        self.assertIn("ro=true", mount_spec)
        self.assertEqual(argv[argv.index("--workdir") + 1], "/workspace")
        self.assertIn("\"network\": \"bridge\"", approval.call_args.args[0])
        self.assertIn("\"read_only_rootfs\": false", approval.call_args.args[0])

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_timeout_triggers_forced_container_cleanup(self):
        responses = [self._result("partial", status="timeout"), self._result()]
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture, patch("container_tools._request_owner_approval", return_value=True):
            ok, result = self.call_tool(action="run", image="python:3.13", command=["sleep", "90"])
        self.assertFalse(ok)
        self.assertIn("timeout", result.casefold())
        self.assertEqual(capture.call_count, 2)
        cleanup = capture.call_args_list[1].args[0]
        self.assertEqual(cleanup[cleanup.index("rm"):cleanup.index("rm") + 2], ["rm", "--force"])

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_failed_forced_cleanup_is_reported_as_an_incomplete_run(self):
        responses = [self._result("done\n"), self._result(exit_code=1, stderr="permission denied")]
        with patch("container_tools.shutil.which", side_effect=lambda name: "docker.exe" if name == "docker" else None), patch(
            "platform_tools._run_shell_capture", side_effect=responses
        ) as capture, patch("container_tools._request_owner_approval", return_value=True):
            ok, result = self.call_tool(action="run", image="python:3.13", command=["true"])
        self.assertFalse(ok)
        self.assertIn("cleanup_warning", json.loads(result))
        self.assertEqual(capture.call_count, 2)

    @unittest.skipUnless(MODULE_AVAILABLE, "container tool module not implemented yet")
    def test_tool_schema_registry_policy_agent_routing_and_approval_label_are_connected(self):
        from analysis_policy import MUTATING_TOOLS, is_mutating_call
        from agent import Agent
        from build_exe import HIDDEN
        from platform_schemas import PLATFORM_FUNCS
        from tools import CONTEXT_TOOLS, TOOL_FUNCS, TOOL_SCHEMAS, tool_catalog_entries

        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item["function"]["name"] == "container_tool")
        self.assertIn("kein Ersatz fuer eine VM", schema["description"])
        self.assertIn("Remote-Endpunkte werden abgelehnt", schema["description"])
        actions = schema["parameters"]["properties"]["action"]["enum"]
        self.assertIn("run", actions)
        self.assertIn("container_tool", PLATFORM_FUNCS)
        self.assertIn("container_tool", TOOL_FUNCS)
        self.assertIn("container_tool", CONTEXT_TOOLS)
        self.assertIn("container_tools", HIDDEN)
        self.assertIn("container_tool", MUTATING_TOOLS)
        self.assertFalse(is_mutating_call("container_tool", {"action": "images"}))
        self.assertTrue(is_mutating_call("container_tool", {"action": "run"}))
        self.assertEqual({row["name"] for row in tool_catalog_entries()}.__contains__("container_tool"), True)
        for prompt in ("Run the test suite in a Docker container", "Fuehre den Build in Podman aus"):
            self.assertIn("container_tool", {row["function"]["name"] for row in Agent(None, None, "test", reflections=False)._tools_for_task(prompt)})
        app = (Path(__file__).resolve().parents[2] / "frontend" / "renderer" / "app.js").read_text(encoding="utf-8")
        self.assertIn('container_run: "Container ausführen"', app)
        self.assertIn('requestCapabilities.includes("container_run")', app)


if __name__ == "__main__":
    unittest.main()
