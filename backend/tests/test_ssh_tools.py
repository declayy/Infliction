from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class SSHToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        self.ws = SimpleNamespace(root=str(self.state))
        self.patcher = patch("ssh_tools._ssh_state_dir", return_value=self.state)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.temp.cleanup)

    def call_tool(self, **args):
        from ssh_tools import ssh_tool

        return ssh_tool(self.ws, **args)

    @staticmethod
    def key_line(key_type="ssh-ed25519", payload=b"infliction-test-host-key"):
        if key_type == "ssh-ed25519":
            key_blob = (len(key_type).to_bytes(4, "big") + key_type.encode()
                        + (32).to_bytes(4, "big") + payload[:32].ljust(32, b"x"))
        else:
            raise AssertionError("Test helper only creates valid Ed25519 keys")
        return f"{key_type} {base64.b64encode(key_blob).decode()} test-host"

    def approve(self, value=True):
        patcher = patch("lab_approval.APPROVALS.request", return_value=value)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def test_listing_is_empty_and_does_not_create_state(self):
        ok, result = self.call_tool(action="list")
        self.assertTrue(ok, result)
        self.assertEqual(json.loads(result)["targets"], [])
        self.assertFalse((self.state / "targets.json").exists())

    def test_listing_is_paged_and_reports_a_stable_continuation_offset(self):
        from ssh_tools import _write_targets

        _write_targets({
            f"lab-{index}": {
                "hostname": f"host-{index}.example", "username": "dev",
                "port": 22, "identity_file": "", "host_key": None,
            }
            for index in range(5)
        })
        ok, result = self.call_tool(action="list", offset=2, limit=2)
        self.assertTrue(ok, result)
        payload = json.loads(result)
        self.assertEqual(payload["total"], 5)
        self.assertEqual(payload["returned"], 2)
        self.assertTrue(payload["more"])
        self.assertEqual(payload["next_offset"], 4)
        self.assertEqual([row["alias"] for row in payload["targets"]], ["lab-2", "lab-3"])

    def test_target_addition_requires_owner_popup_and_never_stores_key_material(self):
        approval = self.approve(False)
        ok, result = self.call_tool(
            action="add", alias="lab", hostname="192.0.2.10", username="research",
        )
        self.assertFalse(ok)
        self.assertIn("abgelehnt", result.casefold())
        self.assertEqual(approval.call_args.kwargs["capabilities"], ["ssh_target_config"])
        self.assertFalse((self.state / "targets.json").exists())

        self.approve(True)
        key_path = self.state / "private-key"
        key_path.write_text("PRIVATE KEY MUST NEVER BE COPIED", encoding="utf-8")
        ok, result = self.call_tool(
            action="add", alias="lab", hostname="192.0.2.10", username="research",
            identity_file=str(key_path),
        )
        self.assertTrue(ok, result)
        saved = (self.state / "targets.json").read_text(encoding="utf-8")
        self.assertNotIn("PRIVATE KEY MUST NEVER BE COPIED", saved)
        self.assertEqual(json.loads(saved)["targets"]["lab"]["identity_file"], str(key_path))

    def test_relative_identity_path_is_rejected_before_target_approval(self):
        approval = self.approve(True)
        ok, result = self.call_tool(
            action="add", alias="lab", hostname="lab.example", username="dev",
            identity_file=".ssh/id_ed25519",
        )
        self.assertFalse(ok)
        self.assertIn("absoluter pfad", result.casefold())
        approval.assert_not_called()

    def test_corrupt_target_store_is_reported_without_replacement(self):
        path = self.state / "targets.json"
        original = "{broken"
        path.write_text(original, encoding="utf-8")
        ok, result = self.call_tool(action="list")
        self.assertFalse(ok)
        self.assertIn("beschaedigt", result.casefold())
        self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_invalid_store_version_does_not_accept_boolean_as_version_one(self):
        (self.state / "targets.json").write_text(
            json.dumps({"version": True, "targets": {}}), encoding="utf-8",
        )
        ok, result = self.call_tool(action="list")
        self.assertFalse(ok)
        self.assertIn("ungueltiges schema", result.casefold())

    def test_host_discovery_only_returns_untrusted_candidate_fingerprints(self):
        self.approve(True)
        key = self.key_line().split()
        scan_result = {
            "status": "completed", "exit_code": 0,
            "stdout": f"# comment\nlab {key[0]} {key[1]}\n", "stderr": "",
            "stdout_truncated": False,
        }
        with patch("ssh_tools.shutil.which", return_value="ssh-keyscan.exe"), patch(
            "platform_tools._run_shell_capture", return_value=scan_result,
        ) as run:
            ok, result = self.call_tool(action="discover", hostname="lab.example", port=2202)
        self.assertTrue(ok, result)
        payload = json.loads(result)
        self.assertTrue(payload["candidates"])
        self.assertTrue(payload["candidates"][0]["fingerprint"].startswith("SHA256:"))
        self.assertFalse(payload["trusted"])
        argv = run.call_args.args[0]
        self.assertEqual(argv[:5], ["ssh-keyscan.exe", "-T", "5", "-p", "2202"])
        self.assertEqual(argv[-1], "lab.example")

    def test_host_discovery_reports_no_keys_as_failure(self):
        self.approve(True)
        with patch("ssh_tools.shutil.which", return_value="ssh-keyscan.exe"), patch(
            "platform_tools._run_shell_capture",
            return_value={"status": "completed", "exit_code": 1,
                          "stdout": "", "stderr": "Name resolution failed"},
        ):
            ok, result = self.call_tool(action="discover", hostname="missing.example")
        self.assertFalse(ok)
        payload = json.loads(result)
        self.assertEqual(payload["status"], "no_valid_host_keys")
        self.assertFalse(payload["candidates"])

    def test_host_discovery_requires_owner_approval_before_network_call(self):
        approval = self.approve(False)
        with patch("ssh_tools.shutil.which", return_value="ssh-keyscan.exe"), patch(
            "platform_tools._run_shell_capture"
        ) as run:
            ok, result = self.call_tool(action="discover", hostname="lab.example")
        self.assertFalse(ok)
        self.assertIn("abgelehnt", result.casefold())
        approval.assert_called_once()
        run.assert_not_called()

    def test_oversized_tool_result_is_valid_json_and_explicitly_rejected(self):
        from ssh_tools import _bounded_output

        payload = json.loads(_bounded_output({"large": "x" * 30_000}))
        self.assertIn("error", payload)
        self.assertEqual(payload["limit"], 24_000)

    def test_invalid_host_and_ssh_keyscan_option_injection_are_rejected(self):
        ok, result = self.call_tool(action="discover", hostname="-oProxyCommand=evil")
        self.assertFalse(ok)
        self.assertIn("hostname", result.casefold())

    def test_trust_pins_public_key_only_after_owner_sees_fingerprint(self):
        self.approve(True)
        self.call_tool(action="add", alias="lab", hostname="lab.example", username="dev")
        self.approve(True)
        key = self.key_line()
        ok, result = self.call_tool(action="trust", alias="lab", host_key=key)
        self.assertTrue(ok, result)
        payload = json.loads(result)
        self.assertTrue(payload["fingerprint"].startswith("SHA256:"))
        saved = (self.state / "targets.json").read_text(encoding="utf-8")
        self.assertIn("ssh-ed25519", saved)
        self.assertIn(payload["fingerprint"], saved)

    def test_trust_rejects_malformed_or_unsupported_key_without_writing(self):
        self.approve(True)
        self.call_tool(action="add", alias="lab", hostname="lab.example", username="dev")
        for key in ("ssh-dss AAAA", "ssh-ed25519 not-base64!", "", "ssh-ed25519 AAAA\n* evil"):
            with self.subTest(key=key):
                ok, result = self.call_tool(action="trust", alias="lab", host_key=key)
                self.assertFalse(ok)
                self.assertIn("host-key", result.casefold())
        self.assertNotIn("host_key\": {\n        \"type\": \"ssh-ed25519\"", 
                         (self.state / "targets.json").read_text(encoding="utf-8"))

    def test_exec_needs_pinned_key_and_owner_approval_then_uses_strict_isolated_ssh(self):
        from ssh_tools import ssh_tool

        self.approve(True)
        self.call_tool(action="add", alias="lab", hostname="lab.example", username="dev")
        self.approve(True)
        self.call_tool(action="trust", alias="lab", host_key=self.key_line())

        approval = self.approve(False)
        with patch("ssh_tools.shutil.which", return_value="ssh.exe"), patch(
            "platform_tools._run_shell_capture"
        ) as run:
            ok, result = ssh_tool(self.ws, action="exec", alias="lab", command="uname -a")
        self.assertFalse(ok)
        self.assertIn("abgelehnt", result.casefold())
        run.assert_not_called()
        self.assertEqual(approval.call_args.kwargs["capabilities"], ["ssh_remote_command"])
        self.assertIn("uname -a", approval.call_args.kwargs["resource"])

        self.approve(True)
        observed_known_hosts = []
        def capture(argv, **kwargs):
            path_arg = next(item for item in argv if item.startswith("UserKnownHostsFile="))
            key_path = Path(path_arg.split("=", 1)[1])
            observed_known_hosts.append((key_path.read_text(encoding="ascii"), key_path.exists()))
            return {"status": "completed", "exit_code": 0, "stdout": "Linux\n", "stderr": ""}

        with patch("ssh_tools.shutil.which", return_value="ssh.exe"), patch(
            "platform_tools._run_shell_capture", side_effect=capture,
        ) as run:
            ok, result = ssh_tool(
                self.ws, action="exec", alias="lab", command="uname -a", timeout=47,
                context=SimpleNamespace(cancel_event="cancel-token"),
            )
        self.assertTrue(ok, result)
        payload = json.loads(result)
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(payload["stdout"], "Linux\n")
        argv = run.call_args.args[0]
        self.assertIn("-F", argv)
        self.assertIn("none", argv)
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertIn("UpdateHostKeys=no", argv)
        self.assertIn("ForwardAgent=no", argv)
        self.assertIn("PreferredAuthentications=publickey", argv)
        self.assertIn("PasswordAuthentication=no", argv)
        self.assertIn("KbdInteractiveAuthentication=no", argv)
        self.assertIn("GlobalKnownHostsFile=none", argv)
        known_hosts_argument = next(item for item in argv if item.startswith("UserKnownHostsFile="))
        self.assertTrue(known_hosts_argument.endswith(".tmp"))
        self.assertEqual(argv[-2:], ["dev@lab.example", "uname -a"])
        self.assertIn("infliction-lab ssh-ed25519", observed_known_hosts[0][0])
        self.assertTrue(observed_known_hosts[0][1])
        self.assertFalse(Path(known_hosts_argument.split("=", 1)[1]).exists())
        self.assertEqual(run.call_args.kwargs["timeout"], 47)
        self.assertEqual(run.call_args.kwargs["cancel_event"], "cancel-token")

    def test_exec_does_not_connect_for_missing_or_changed_host_key(self):
        self.approve(True)
        self.call_tool(action="add", alias="lab", hostname="lab.example", username="dev")
        with patch("ssh_tools.shutil.which", return_value="ssh.exe"), patch(
            "platform_tools._run_shell_capture"
        ) as run:
            ok, result = self.call_tool(action="exec", alias="lab", command="id")
        self.assertFalse(ok)
        self.assertIn("keinen verifizierten host-key", result.casefold())
        run.assert_not_called()

    def test_host_key_rotation_requires_a_second_popup_and_preserves_old_pin_on_denial(self):
        self.approve(True)
        self.call_tool(action="add", alias="lab", hostname="lab.example", username="dev")
        self.approve(True)
        self.call_tool(action="trust", alias="lab", host_key=self.key_line())
        before = json.loads((self.state / "targets.json").read_text(encoding="utf-8"))
        changed_key = self.key_line(payload=b"different-host-key-bytes!!!")
        approval = self.approve(False)
        ok, result = self.call_tool(action="trust", alias="lab", host_key=changed_key)
        self.assertFalse(ok)
        self.assertIn("unveraendert", result.casefold())
        self.assertIn(before["targets"]["lab"]["host_key"]["fingerprint"],
                      approval.call_args.kwargs["resource"])
        after = json.loads((self.state / "targets.json").read_text(encoding="utf-8"))
        self.assertEqual(after, before)

    def test_removing_an_ssh_target_requires_owner_approval(self):
        self.approve(True)
        self.call_tool(action="add", alias="lab", hostname="lab.example", username="dev")
        denied = self.approve(False)
        ok, result = self.call_tool(action="remove", alias="lab")
        self.assertFalse(ok)
        self.assertIn("abgelehnt", result.casefold())
        denied.assert_called_once()
        self.assertEqual(json.loads((self.state / "targets.json").read_text(encoding="utf-8"))["targets"].keys(), {"lab"})

        self.approve(True)
        ok, result = self.call_tool(action="remove", alias="lab")
        self.assertTrue(ok, result)
        self.assertEqual(json.loads((self.state / "targets.json").read_text(encoding="utf-8"))["targets"], {})

    def test_unknown_action_does_not_fall_through_to_execution(self):
        ok, result = self.call_tool(action="run", alias="lab", command="id")
        self.assertFalse(ok)
        self.assertIn("unbekannte ssh-aktion", result.casefold())


class SSHRegistrationTests(unittest.TestCase):
    def test_schema_handler_context_and_intent_route_are_registered(self):
        from agent import Agent
        from tools import CONTEXT_TOOLS, TOOL_FUNCS, TOOL_SCHEMAS

        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item["function"]["name"] == "ssh_tool")
        self.assertEqual(schema["parameters"]["properties"]["action"]["enum"],
                         ["list", "discover", "add", "trust", "remove", "exec"])
        self.assertIn("ssh_tool", TOOL_FUNCS)
        self.assertIn("ssh_tool", CONTEXT_TOOLS)
        for prompt in (
            "connect to the VPS over SSH and inspect the service",
            "Verbinde dich per SSH mit meinem Server",
        ):
            with self.subTest(prompt=prompt):
                names = {item["function"]["name"] for item in
                         Agent(None, None, "test", reflections=False)._tools_for_task(prompt)}
                self.assertIn("ssh_tool", names)

    def test_run_tool_routes_into_the_platform_registry(self):
        from tools import Workspace, run_tool

        with tempfile.TemporaryDirectory() as state, tempfile.TemporaryDirectory() as root:
            with patch("ssh_tools._ssh_state_dir", return_value=Path(state)):
                workspace = Workspace(root)
                ok, result = run_tool(workspace, "ssh_tool", {"action": "list"})
        self.assertTrue(ok, result)
        self.assertEqual(json.loads(result)["targets"], [])

    def test_ssh_listing_is_read_only_but_config_and_remote_execution_are_mutating(self):
        from analysis_policy import MUTATING_TOOLS, is_mutating_call

        self.assertIn("ssh_tool", MUTATING_TOOLS)
        self.assertFalse(is_mutating_call("ssh_tool", {"action": "list"}))
        self.assertTrue(is_mutating_call("ssh_tool", {"action": "discover", "hostname": "lab"}))
        for action in ("add", "trust", "remove", "exec"):
            with self.subTest(action=action):
                self.assertTrue(is_mutating_call("ssh_tool", {"action": action}))


if __name__ == "__main__":
    unittest.main()
