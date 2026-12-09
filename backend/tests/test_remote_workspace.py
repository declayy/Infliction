from __future__ import annotations

import base64
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class RemoteWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "workspace"
        self.root.mkdir()
        self.state = Path(self.temp.name) / "ssh-state"
        self.state.mkdir()
        self.patcher = patch("ssh_tools._ssh_state_dir", return_value=self.state)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.temp.cleanup)
        self.ws = self.workspace()
        self.add_trusted_target()

    def workspace(self):
        from tools import Workspace

        return Workspace(str(self.root))

    @staticmethod
    def key_line(payload=b"remote-workspace-test-key"):
        kind = "ssh-ed25519"
        blob = (len(kind).to_bytes(4, "big") + kind.encode()
                + (32).to_bytes(4, "big") + payload[:32].ljust(32, b"x"))
        return f"{kind} {base64.b64encode(blob).decode()} test-host"

    def add_trusted_target(self, alias="lab"):
        from ssh_tools import _parse_key_line, _write_targets

        kind, encoded, fingerprint = _parse_key_line(self.key_line())
        _write_targets({alias: {
            "hostname": "lab.example", "username": "dev", "port": 22,
            "identity_file": "", "host_key": {
                "type": kind, "key": encoded, "fingerprint": fingerprint,
            },
        }})

    def approve(self, value=True):
        patcher = patch("lab_approval.APPROVALS.request", return_value=value)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def call(self, **args):
        from remote_workspace import remote_workspace_tool

        return remote_workspace_tool(self.ws, **args)

    def map_workspace(self):
        self.approve(True)
        ok, result = self.call(action="map", alias="lab", remote_root="/srv/project")
        self.assertTrue(ok, result)
        return result

    def test_list_reports_workspace_mapping_without_creating_state(self):
        ok, result = self.call(action="list")

        self.assertTrue(ok, result)
        payload = json.loads(result)
        self.assertFalse(payload["mapped"])
        self.assertFalse((self.state / "remote_workspaces.json").exists())

    def test_mapping_requires_a_pinned_ssh_target_and_owner_approval(self):
        from ssh_tools import _write_targets

        _write_targets({"lab": {
            "hostname": "lab.example", "username": "dev", "port": 22,
            "identity_file": "", "host_key": None,
        }})
        approval = self.approve(True)
        ok, result = self.call(action="map", alias="lab", remote_root="/srv/project")
        self.assertFalse(ok)
        self.assertIn("Host-Key", result)
        approval.assert_not_called()
        self.assertFalse((self.state / "remote_workspaces.json").exists())

        self.add_trusted_target()
        approval = self.approve(False)
        ok, result = self.call(action="map", alias="lab", remote_root="/srv/project")
        self.assertFalse(ok)
        self.assertIn("abgelehnt", result.casefold())
        self.assertEqual(approval.call_args.kwargs["capabilities"], ["ssh_remote_workspace_config"])
        self.assertFalse((self.state / "remote_workspaces.json").exists())

    def test_mapping_persists_only_workspace_target_and_remote_root(self):
        approval = self.approve(True)
        ok, result = self.call(action="map", alias="lab", remote_root="/srv/my project")

        self.assertTrue(ok, result)
        self.assertIn("/srv/my project", approval.call_args.kwargs["resource"])
        saved = json.loads((self.state / "remote_workspaces.json").read_text(encoding="utf-8"))
        row = next(iter(saved["workspaces"].values()))
        self.assertEqual(row["target_alias"], "lab")
        self.assertEqual(row["remote_root"], "/srv/my project")
        self.assertEqual((row["hostname"], row["username"], row["port"]), ("lab.example", "dev", 22))
        self.assertNotIn("private_key", json.dumps(saved))
        self.assertIn(str(self.root.resolve()), row["workspace_root"])

    def test_mapping_rejects_remote_traversal_and_control_characters(self):
        self.approve(True)
        for remote_root in ("relative/path", "/srv/../etc", "/srv/project\n!rm file", "/srv//project"):
            with self.subTest(remote_root=remote_root):
                ok, result = self.call(action="map", alias="lab", remote_root=remote_root)
                self.assertFalse(ok)
                self.assertIn("remote_root", result)
        self.assertFalse((self.state / "remote_workspaces.json").exists())

    def test_sync_rejects_workspace_escape_and_local_symlinks(self):
        self.map_workspace()
        (self.root / "inside.txt").write_text("ok", encoding="utf-8")
        link = self.root / "link.txt"
        try:
            link.symlink_to(self.root / "inside.txt")
        except OSError:
            pass
        for path in ("../outside.txt", str(self.root / "inside.txt"), "link.txt", "folder/../../outside"):
            with self.subTest(path=path):
                if path == "link.txt" and not link.is_symlink():
                    with patch("tools._is_linklike", return_value=True):
                        ok, result = self.call(action="sync", alias="lab", direction="push", files=[path], allow_overwrite=True)
                else:
                    ok, result = self.call(action="sync", alias="lab", direction="push", files=[path], allow_overwrite=True)
                self.assertFalse(ok)
                self.assertIn("path", result.casefold())

    def test_sync_owner_denial_prevents_any_sftp_connection(self):
        self.map_workspace()
        (self.root / "source file.txt").write_text("payload", encoding="utf-8")
        approval = self.approve(False)
        with patch("platform_tools._run_shell_capture") as run:
            ok, result = self.call(
                action="sync", alias="lab", direction="push",
                files=["source file.txt"], allow_overwrite=True,
            )

        self.assertFalse(ok)
        self.assertIn("abgelehnt", result.casefold())
        self.assertIn("source file.txt", approval.call_args.kwargs["resource"])
        self.assertEqual(approval.call_args.kwargs["capabilities"], ["ssh_remote_workspace_sync"])
        run.assert_not_called()

    def test_push_uses_pinned_sftp_and_reports_explicit_atomic_file_replacements(self):
        self.map_workspace()
        local = self.root / "src" / "Alpha File.py"
        local.parent.mkdir()
        local.write_bytes(b"print('hello')\n")
        approval = self.approve(True)
        with patch("ssh_tools.shutil.which", return_value="sftp.exe"), patch(
            "platform_tools._run_shell_capture",
            return_value={"status": "completed", "exit_code": 0, "stdout": "", "stderr": ""},
        ) as run:
            ok, result = self.call(
                action="sync", alias="lab", direction="push",
                files=["src/Alpha File.py"], allow_overwrite=True,
            )

        self.assertTrue(ok, result)
        payload = json.loads(result)
        self.assertEqual(payload["direction"], "push")
        self.assertEqual(payload["files"][0]["sha256"], "03e693d9f2f687e0f40e36a8df7fcb4d1c22974012b7c2a55c000eb30f305824")
        self.assertIn("Push kann die angegebenen Remote-Ziele ersetzen", approval.call_args.kwargs["resource"])
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "sftp.exe")
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertIn("UserKnownHostsFile=", " ".join(argv))
        self.assertEqual(argv[-1], "dev@lab.example")
        batches = [call.kwargs["input_text"] for call in run.call_args_list]
        self.assertIn("cd \"/srv/project\"", batches[0])
        self.assertIn("put -f ", batches[0])
        self.assertIn("rename ", batches[1])
        self.assertEqual(len(batches), 2)

    def test_pull_stages_bytes_and_checkpoints_before_atomic_local_replace(self):
        self.map_workspace()
        target = self.root / "src" / "download.bin"
        target.parent.mkdir()
        target.write_bytes(b"old")
        captured = {}

        def fake_sftp(argv, **kwargs):
            batch = kwargs["input_text"]
            if "ls -ln" in batch:
                return {"status": "completed", "exit_code": 0,
                        "stdout": "-rw-r--r-- 1 1000 1000 16 Jun 10 12:00 download.bin\n", "stderr": ""}
            match = re.search(r'^get\s+"[^"]+"\s+"([^"]+)"$', batch, re.MULTILINE)
            self.assertIsNotNone(match, batch)
            captured["stage"] = Path(match.group(1))
            captured["stage"].write_bytes(b"new remote bytes")
            return {"status": "completed", "exit_code": 0, "stdout": "", "stderr": ""}

        approval = self.approve(True)
        snapshot = SimpleNamespace(snapshot_file=lambda *args, **kwargs: {"id": "cp-1"})
        with patch("ssh_tools.shutil.which", return_value="sftp.exe"), patch(
            "platform_tools._run_shell_capture", side_effect=fake_sftp,
        ), patch("checkpoints.store_for", return_value=snapshot) as store:
            ok, result = self.call(
                action="sync", alias="lab", direction="pull",
                files=["src/download.bin"], allow_overwrite=True,
            )

        self.assertTrue(ok, result)
        self.assertEqual(target.read_bytes(), b"new remote bytes")
        self.assertEqual(str(store.call_args.args[0]), str(self.root.resolve()))
        self.assertIn("src/download.bin", approval.call_args.kwargs["resource"])
        self.assertEqual(json.loads(result)["files"][0]["size"], len(b"new remote bytes"))

    def test_pull_failure_keeps_existing_local_file_unchanged(self):
        self.map_workspace()
        target = self.root / "data.bin"
        target.write_bytes(b"local")
        self.approve(True)
        with patch("ssh_tools.shutil.which", return_value="sftp.exe"), patch(
            "platform_tools._run_shell_capture",
            return_value={"status": "completed", "exit_code": 1,
                          "stdout": "", "stderr": "No such file"},
        ):
            ok, result = self.call(
                action="sync", alias="lab", direction="pull", files=["data.bin"],
                allow_overwrite=True,
            )
        self.assertFalse(ok)
        self.assertEqual(target.read_bytes(), b"local")
        self.assertIn("remote_path_missing", json.loads(result)["error"]["code"])

    def test_pull_rejects_remote_size_over_limit_before_downloading(self):
        self.map_workspace()
        target = self.root / "large.bin"
        self.approve(True)
        with patch("ssh_tools.shutil.which", return_value="sftp.exe"), patch(
            "platform_tools._run_shell_capture",
            return_value={"status": "completed", "exit_code": 0,
                          "stdout": f"-rw-r--r-- 1 1000 1000 {32 * 1024 * 1024 + 1} Jun 10 12:00 large.bin\n", "stderr": ""},
        ) as run:
            ok, result = self.call(
                action="sync", alias="lab", direction="pull", files=["large.bin"],
                allow_overwrite=False,
            )
        self.assertFalse(ok)
        self.assertEqual(json.loads(result)["error"]["code"], "remote_file_too_large")
        self.assertEqual(run.call_count, 1)
        self.assertFalse(target.exists())

    def test_remote_connection_errors_are_classified_with_retry_guidance(self):
        self.map_workspace()
        self.approve(True)
        with patch("ssh_tools.shutil.which", return_value="sftp.exe"), patch(
            "platform_tools._run_shell_capture",
            return_value={"status": "completed", "exit_code": 255,
                          "stdout": "", "stderr": "Connection timed out"},
        ):
            ok, result = self.call(action="inspect", alias="lab")
        self.assertFalse(ok)
        payload = json.loads(result)
        self.assertEqual(payload["error"]["code"], "connection_timeout")
        self.assertTrue(payload["error"]["retryable"])

    def test_sftp_path_permissions_are_not_misreported_as_ssh_authentication_failures(self):
        from remote_workspace import _classify_sftp_error

        path_error = _classify_sftp_error({"stderr": 'remote open("src/a.py"): Permission denied'})
        auth_error = _classify_sftp_error({"stderr": "Permission denied (publickey,password)."})
        self.assertEqual(path_error["code"], "remote_operation_failed")
        self.assertEqual(auth_error["code"], "authentication_failed")

    def test_sftp_timeout_and_cancellation_statuses_remain_actionable_without_stderr(self):
        from remote_workspace import _classify_sftp_error

        timeout = _classify_sftp_error({"status": "timeout", "stderr": ""})
        cancelled = _classify_sftp_error({"status": "cancelled", "stderr": ""})
        self.assertEqual(timeout["code"], "sftp_timeout")
        self.assertTrue(timeout["retryable"])
        self.assertEqual(cancelled["code"], "transfer_cancelled")
        self.assertFalse(cancelled["retryable"])

    def test_workspace_mapping_rejects_repurposed_ssh_alias_even_with_same_host_key(self):
        self.map_workspace()
        from ssh_tools import _read_targets, _write_targets

        targets = _read_targets()
        targets["lab"]["hostname"] = "different.example"
        _write_targets(targets)
        approval = self.approve(True)
        with patch("platform_tools._run_shell_capture") as run:
            ok, result = self.call(action="inspect", alias="lab")
        self.assertFalse(ok)
        self.assertIn("Ziel oder Host-Key hat sich geaendert", result)
        approval.assert_not_called()
        run.assert_not_called()

    def test_remote_workspace_tool_is_registered_and_not_read_only(self):
        from analysis_policy import MUTATING_TOOLS, is_mutating_call
        from tools import CONTEXT_TOOLS, TOOL_FUNCS, TOOL_SCHEMAS

        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item["function"]["name"] == "remote_workspace_tool")
        self.assertIn("sync", schema["parameters"]["properties"]["action"]["enum"])
        self.assertIn("remote_workspace_tool", CONTEXT_TOOLS)
        self.assertIn("remote_workspace_tool", TOOL_FUNCS)
        self.assertIn("remote_workspace_tool", MUTATING_TOOLS)
        self.assertTrue(is_mutating_call("remote_workspace_tool", {"action": "sync"}))
        self.assertFalse(is_mutating_call("remote_workspace_tool", {"action": "list"}))
        from agent import _platform_tools_for_task
        self.assertIn("remote_workspace_tool", _platform_tools_for_task("Synchronisiere Dateien im Remote Workspace"))


if __name__ == "__main__":
    unittest.main()
