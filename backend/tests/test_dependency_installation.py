from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import (
    READONLY_PARALLEL_TOOLS, ToolContext, ToolProcessCancelled, TOOL_FUNCS,
    TOOL_SCHEMAS, Workspace, run_tool,
)
from analysis_policy import MUTATING_TOOLS, READONLY_ANALYSIS_TOOLS
from dependency_installation import _approval_resource


class DependencyInstallationTests(unittest.TestCase):
    def _workspace(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        return root, Workspace(root)

    def test_locked_npm_install_is_registered_and_requires_a_specific_approval(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text(
            json.dumps({"name": "demo", "version": "1.0.0"}), encoding="utf-8",
        )
        (root / "package-lock.json").write_text(
            json.dumps({"name": "demo", "lockfileVersion": 3, "packages": {
                "node_modules/demo-dep": {
                    "version": "1.2.3",
                    "resolved": "https://registry.npmjs.org/demo-dep/-/demo-dep-1.2.3.tgz",
                },
                "node_modules/legacy-dep": {
                    "version": "1.0.0",
                    "resolved": "http://legacy.example.test/legacy-dep.tgz",
                },
            }}),
            encoding="utf-8",
        )
        (root / ".npmrc").write_text(
            "registry=https://packages.example.test/npm/\n", encoding="utf-8",
        )

        self.assertIn("dependency_installation", TOOL_FUNCS)
        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "dependency_installation"
        )
        self.assertIn("npm", schema["parameters"]["properties"]["ecosystem"]["enum"])
        self.assertIn("pnpm", schema["parameters"]["properties"]["ecosystem"]["enum"])
        self.assertIn("yarn", schema["parameters"]["properties"]["ecosystem"]["enum"])
        self.assertIn("go", schema["parameters"]["properties"]["ecosystem"]["enum"])
        self.assertIn("swiftpm", schema["parameters"]["properties"]["ecosystem"]["enum"])
        self.assertIn("maven", schema["parameters"]["properties"]["ecosystem"]["enum"])
        self.assertIn("gradle", schema["parameters"]["properties"]["ecosystem"]["enum"])
        self.assertIn("dependency_installation", MUTATING_TOOLS)
        self.assertNotIn("dependency_installation", READONLY_ANALYSIS_TOOLS)
        self.assertNotIn("dependency_installation", READONLY_PARALLEL_TOOLS)

        with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
            with patch("dependency_installation.shutil.which", return_value="C:/node/npm.cmd"):
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "added packages"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(
                        workspace, "dependency_installation", {"ecosystem": "npm"},
                    )

        self.assertTrue(ok, output)
        approval.assert_called_once()
        self.assertEqual(approval.call_args.kwargs["capabilities"], ["dependency_install"])
        self.assertIn("npm.cmd", approval.call_args.kwargs["resource"])
        self.assertIn("package-lock.json", approval.call_args.kwargs["resource"])
        self.assertIn("https://registry.npmjs.org", approval.call_args.kwargs["resource"])
        self.assertIn("https://packages.example.test", approval.call_args.kwargs["resource"])
        self.assertIn("http://legacy.example.test", approval.call_args.kwargs["resource"])
        argv = subprocess_run.call_args.args[0]
        npm_index = next(index for index, value in enumerate(argv) if value.casefold().endswith("npm.cmd"))
        self.assertEqual(argv[npm_index + 1:npm_index + 3], ["ci", "--ignore-scripts"])
        self.assertFalse(subprocess_run.call_args.kwargs["shell"])

    def test_uv_install_uses_the_locked_graph_and_disables_source_builds_by_default(self):
        root, workspace = self._workspace()
        (root / "pyproject.toml").write_text(
            '[project]\nname="demo"\nversion="1.0.0"\nrequires-python=">=3.11"\n',
            encoding="utf-8",
        )
        (root / "uv.lock").write_text(
            'version = 1\nrevision = 3\nrequires-python = ">=3.11"\n',
            encoding="utf-8",
        )

        with patch("dependency_installation.shutil.which", return_value="C:/uv/uv.exe"):
            with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "Synced"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(
                        workspace, "dependency_installation", {"ecosystem": "uv"},
                    )

        self.assertTrue(ok, output)
        argv = subprocess_run.call_args.args[0]
        self.assertEqual(argv[1:3], ["sync", "--locked"])
        self.assertIn("--inexact", argv)
        self.assertIn("--no-install-workspace", argv)
        self.assertIn("--no-build", argv)
        self.assertIn("uv.lock", approval.call_args.kwargs["resource"])
        self.assertFalse(subprocess_run.call_args.kwargs["shell"])

    def test_pip_install_requires_a_project_venv_hash_mode_and_wheel_only_by_default(self):
        root, workspace = self._workspace()
        requirements = root / "requirements.lock"
        requirements.write_text(
            "example==1.0.0 --hash=sha256:" + "a" * 64 + "\n", encoding="utf-8",
        )
        python = root / ".venv" / "Scripts" / "python.exe"
        python.parent.mkdir(parents=True)
        python.write_bytes(b"fixture")

        with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
            with patch("dependency_installation.subprocess.run") as subprocess_run:
                subprocess_run.return_value.returncode = 0
                subprocess_run.return_value.stdout = "Installed"
                subprocess_run.return_value.stderr = ""
                ok, output = run_tool(
                    workspace, "dependency_installation", {"ecosystem": "pip"},
                )

        self.assertTrue(ok, output)
        argv = subprocess_run.call_args.args[0]
        self.assertIn("--require-hashes", argv)
        self.assertIn("--only-binary=:all:", argv)
        self.assertIn("requirements.lock", approval.call_args.kwargs["resource"])
        self.assertFalse(subprocess_run.call_args.kwargs["shell"])

    def test_pip_refuses_unhashed_dependency_file_includes_before_approval(self):
        root, workspace = self._workspace()
        (root / "requirements.txt").write_text("-r private.txt\n", encoding="utf-8")

        with patch("lab_approval.APPROVALS.request") as approval:
            with patch("dependency_installation.subprocess.run") as subprocess_run:
                ok, output = run_tool(
                    workspace, "dependency_installation", {"ecosystem": "pip"},
                )

        self.assertFalse(ok)
        self.assertIn("Includes sind derzeit nicht unterstützt", output)
        approval.assert_not_called()
        subprocess_run.assert_not_called()

    def test_cargo_fetch_is_locked_and_reports_a_fetch_instead_of_a_build(self):
        root, workspace = self._workspace()
        (root / "Cargo.toml").write_text('[package]\nname="demo"\nversion="0.1.0"\n', encoding="utf-8")
        (root / "Cargo.lock").write_text('version = 4\n', encoding="utf-8")

        with patch("dependency_installation.shutil.which", return_value="C:/rust/bin/cargo.exe"):
            with patch("lab_approval.APPROVALS.request", return_value=True):
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "fetched"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(
                        workspace, "dependency_installation", {"ecosystem": "cargo"},
                    )

        self.assertTrue(ok, output)
        self.assertEqual(json.loads(output)["status"], "fetched")
        self.assertIn("--locked", subprocess_run.call_args.args[0])
        self.assertFalse(subprocess_run.call_args.kwargs["shell"])

    def test_nuget_restore_requires_and_uses_packages_lock_in_locked_mode(self):
        root, workspace = self._workspace()
        (root / "Demo.csproj").write_text(
            '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>',
            encoding="utf-8",
        )
        (root / "packages.lock.json").write_text(
            '{"version":1,"dependencies":{}}', encoding="utf-8",
        )

        with patch("dependency_installation.shutil.which", return_value="C:/dotnet/dotnet.exe"):
            with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "Restored"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(
                        workspace, "dependency_installation", {"ecosystem": "nuget"},
                    )

        self.assertTrue(ok, output)
        argv = subprocess_run.call_args.args[0]
        self.assertIn("--locked-mode", argv)
        self.assertIn("packages.lock.json", approval.call_args.kwargs["resource"])
        self.assertFalse(subprocess_run.call_args.kwargs["shell"])

    def test_agent_cancellation_terminates_dependency_manager_process(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        (root / "package-lock.json").write_text(
            '{"name":"demo","lockfileVersion":3,"packages":{}}', encoding="utf-8",
        )
        import threading
        cancelled = threading.Event()
        cancelled.set()

        with patch("dependency_installation.shutil.which", return_value="C:/node/npm.cmd"):
            with patch("lab_approval.APPROVALS.request", return_value=True):
                with patch(
                    "tools._run_subprocess_cancellable",
                    side_effect=ToolProcessCancelled("partial output", ""),
                ) as runner:
                    ok, output = run_tool(
                        workspace, "dependency_installation", {"ecosystem": "npm"},
                        context=ToolContext(cancel_event=cancelled),
                    )

        self.assertFalse(ok)
        self.assertEqual(json.loads(output)["status"], "cancelled")
        self.assertIs(runner.call_args.kwargs["cancel_event"], cancelled)

    def test_denied_approval_does_not_start_the_package_manager(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        (root / "package-lock.json").write_text(
            '{"name":"demo","lockfileVersion":3,"packages":{}}', encoding="utf-8",
        )

        with patch("dependency_installation.shutil.which", return_value="C:/node/npm.cmd"):
            with patch("lab_approval.APPROVALS.request", return_value=False) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    ok, output = run_tool(
                        workspace, "dependency_installation", {"ecosystem": "npm"},
                    )

        self.assertFalse(ok)
        self.assertIn("Freigabe abgelehnt", output)
        approval.assert_called_once()
        subprocess_run.assert_not_called()

    def test_lockfile_change_while_waiting_for_approval_aborts_install(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        lock = root / "package-lock.json"
        lock.write_text('{"name":"demo","lockfileVersion":3,"packages":{}}', encoding="utf-8")

        def change_lock(**_kwargs):
            lock.write_text('{"name":"demo","lockfileVersion":3,"packages":{"x":{}}}', encoding="utf-8")
            return True

        with patch("dependency_installation.shutil.which", return_value="C:/node/npm.cmd"):
            with patch("lab_approval.APPROVALS.request", side_effect=change_lock):
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    ok, output = run_tool(
                        workspace, "dependency_installation", {"ecosystem": "npm"},
                    )

        self.assertFalse(ok)
        self.assertIn("hat sich seit der Freigabe geändert", output)
        subprocess_run.assert_not_called()

    def test_project_source_config_change_while_waiting_for_approval_aborts_install(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        (root / "package-lock.json").write_text(
            '{"name":"demo","lockfileVersion":3,"packages":{}}', encoding="utf-8",
        )
        npmrc = root / ".npmrc"
        npmrc.write_text("registry=https://registry.npmjs.org/\n", encoding="utf-8")

        def change_source(**_kwargs):
            npmrc.write_text("registry=https://other.example.test/\n", encoding="utf-8")
            return True

        with patch("dependency_installation.shutil.which", return_value="C:/node/npm.cmd"):
            with patch("lab_approval.APPROVALS.request", side_effect=change_source):
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    ok, output = run_tool(
                        workspace, "dependency_installation", {"ecosystem": "npm"},
                    )

        self.assertFalse(ok)
        self.assertIn("Projektquellen-Konfiguration", output)
        subprocess_run.assert_not_called()

    def test_environment_registry_change_while_waiting_for_approval_aborts_install(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        (root / "package-lock.json").write_text(
            '{"name":"demo","lockfileVersion":3,"packages":{}}', encoding="utf-8",
        )

        def change_registry(**_kwargs):
            os.environ["NPM_CONFIG_REGISTRY"] = "https://changed.example.test/"
            return True

        with patch.dict(os.environ, {"NPM_CONFIG_REGISTRY": "https://approved.example.test/"}):
            with patch("dependency_installation.shutil.which", return_value="C:/node/npm.cmd"):
                with patch("lab_approval.APPROVALS.request", side_effect=change_registry):
                    with patch("dependency_installation.subprocess.run") as subprocess_run:
                        ok, output = run_tool(
                            workspace, "dependency_installation", {"ecosystem": "npm"},
                        )

        self.assertFalse(ok)
        self.assertIn("Paketquellen", output)
        subprocess_run.assert_not_called()

    def test_environment_registry_path_change_while_waiting_for_approval_aborts_install(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        (root / "package-lock.json").write_text(
            '{"name":"demo","lockfileVersion":3,"packages":{}}', encoding="utf-8",
        )

        def change_registry_path(**_kwargs):
            os.environ["NPM_CONFIG_REGISTRY"] = "https://registry.example.test/other/"
            return True

        with patch.dict(os.environ, {"NPM_CONFIG_REGISTRY": "https://registry.example.test/approved/"}):
            with patch("dependency_installation.shutil.which", return_value="C:/node/npm.cmd"):
                with patch("lab_approval.APPROVALS.request", side_effect=change_registry_path):
                    with patch("dependency_installation.subprocess.run") as subprocess_run:
                        ok, output = run_tool(
                            workspace, "dependency_installation", {"ecosystem": "npm"},
                        )

        self.assertFalse(ok)
        self.assertIn("Paketquellen", output)
        subprocess_run.assert_not_called()

    def test_user_npmrc_is_shown_and_pinned_while_waiting_for_approval(self):
        root, workspace = self._workspace()
        user_home_dir = tempfile.TemporaryDirectory()
        self.addCleanup(user_home_dir.cleanup)
        user_home = Path(user_home_dir.name)
        user_npmrc = user_home / ".npmrc"
        user_npmrc.write_text("registry=https://approved.example.test/\n", encoding="utf-8")
        (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        (root / "package-lock.json").write_text(
            '{"name":"demo","lockfileVersion":3,"packages":{}}', encoding="utf-8",
        )

        def change_user_source(**_kwargs):
            user_npmrc.write_text("registry=https://changed.example.test/\n", encoding="utf-8")
            return True

        with patch.dict(os.environ, {"USERPROFILE": str(user_home), "HOME": str(user_home)}):
            with patch("dependency_installation.shutil.which", return_value="C:/node/npm.cmd"):
                with patch("lab_approval.APPROVALS.request", side_effect=change_user_source) as approval:
                    with patch("dependency_installation.subprocess.run") as subprocess_run:
                        ok, output = run_tool(
                            workspace, "dependency_installation", {"ecosystem": "npm"},
                        )

        self.assertIn(str(user_npmrc), approval.call_args.kwargs["resource"])
        self.assertIn("https://approved.example.test", approval.call_args.kwargs["resource"])
        self.assertFalse(ok)
        self.assertIn("seit der Freigabe geändert", output)
        subprocess_run.assert_not_called()

    def test_yarn_registry_environment_reference_is_resolved_and_pinned(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text(
            json.dumps({"name": "demo", "packageManager": "yarn@4.14.0"}),
            encoding="utf-8",
        )
        (root / "yarn.lock").write_text("__metadata:\n  version: 8\n", encoding="utf-8")
        (root / ".yarnrc.yml").write_text(
            'npmRegistryServer: "https://${REGISTRY_HOST}/npm"\n', encoding="utf-8",
        )

        def change_registry(**_kwargs):
            os.environ["REGISTRY_HOST"] = "changed.example.test"
            return True

        with patch.dict(os.environ, {"REGISTRY_HOST": "approved.example.test"}):
            with patch("dependency_installation.shutil.which", return_value="C:/node/yarn.cmd"):
                with patch("lab_approval.APPROVALS.request", side_effect=change_registry) as approval:
                    with patch("dependency_installation.subprocess.run") as subprocess_run:
                        ok, output = run_tool(workspace, "dependency_installation", {
                            "ecosystem": "yarn",
                        })

        self.assertIn("https://approved.example.test", approval.call_args.kwargs["resource"])
        self.assertFalse(ok)
        self.assertIn("seit der Freigabe geändert", output)
        subprocess_run.assert_not_called()

    def test_npm_install_scripts_are_allowed_only_when_shown_in_approval_plan(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        (root / "package-lock.json").write_text(
            '{"name":"demo","lockfileVersion":3,"packages":{}}', encoding="utf-8",
        )

        with patch("dependency_installation.shutil.which", return_value="C:/node/npm.cmd"):
            with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "installed"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(workspace, "dependency_installation", {
                        "ecosystem": "npm", "allow_build_scripts": True,
                    })

        self.assertTrue(ok, output)
        argv = subprocess_run.call_args.args[0]
        self.assertNotIn("--ignore-scripts", argv)
        resource = approval.call_args.kwargs["resource"]
        self.assertIn("npm-Lifecycle-Skripte dürfen laufen", resource)
        self.assertIn("vom aktuellen Benutzer beschreibbaren Pfaden", resource)
        self.assertIn("Netzwerkzugriff", resource)

    def test_pnpm_uses_frozen_lock_and_disables_scripts_by_default(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text(
            json.dumps({"name": "demo", "packageManager": "pnpm@12.0.0"}),
            encoding="utf-8",
        )
        (root / "pnpm-lock.yaml").write_text(
            "lockfileVersion: '9.0'\nsettings:\n  autoInstallPeers: true\n",
            encoding="utf-8",
        )
        (root / ".npmrc").write_text(
            "registry=https://packages.example.test/npm/\n", encoding="utf-8",
        )

        with patch("dependency_installation.shutil.which", return_value="C:/node/pnpm.cmd"):
            with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "installed"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(workspace, "dependency_installation", {
                        "ecosystem": "pnpm",
                    })

        self.assertTrue(ok, output)
        argv = subprocess_run.call_args.args[0]
        self.assertEqual(argv[-4:], [
            "install", "--frozen-lockfile", "--ignore-scripts", "--ignore-pnpmfile",
        ])
        self.assertIn("pnpm-lock.yaml", approval.call_args.kwargs["resource"])
        self.assertIn("https://packages.example.test", approval.call_args.kwargs["resource"])

    def test_pnpm_script_approval_explicitly_includes_pnpmfile_hooks(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text(
            json.dumps({"name": "demo", "packageManager": "pnpm@12.0.0"}),
            encoding="utf-8",
        )
        (root / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
        (root / ".pnpmfile.cjs").write_text("module.exports = {}\n", encoding="utf-8")

        with patch("dependency_installation.shutil.which", return_value="C:/node/pnpm.cmd"):
            with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "installed"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(workspace, "dependency_installation", {
                        "ecosystem": "pnpm", "allow_build_scripts": True,
                    })

        self.assertTrue(ok, output)
        argv = subprocess_run.call_args.args[0]
        self.assertNotIn("--ignore-scripts", argv)
        self.assertNotIn("--ignore-pnpmfile", argv)
        self.assertIn("pnpmfile-Hooks können beliebigen Code", approval.call_args.kwargs["resource"])

    def test_pnpm_workspace_members_are_pinned_until_approval_returns(self):
        root, workspace = self._workspace()
        packages = root / "packages"
        member = packages / "app"
        member.mkdir(parents=True)
        (root / "package.json").write_text(
            json.dumps({"name": "demo", "packageManager": "pnpm@11.0.0"}),
            encoding="utf-8",
        )
        (root / "pnpm-workspace.yaml").write_text("packages:\n  - packages/*\n", encoding="utf-8")
        (root / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
        member_manifest = member / "package.json"
        member_manifest.write_text(json.dumps({"name": "app", "version": "1.0.0"}), encoding="utf-8")

        def mutate_member_manifest(**_kwargs):
            member_manifest.write_text(json.dumps({"name": "app", "version": "2.0.0"}), encoding="utf-8")
            return True

        with patch("dependency_installation.shutil.which", return_value="C:/node/pnpm.cmd"):
            with patch("lab_approval.APPROVALS.request", side_effect=mutate_member_manifest) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    ok, output = run_tool(workspace, "dependency_installation", {
                        "ecosystem": "pnpm",
                    })

        self.assertFalse(ok)
        self.assertIn("seit der Freigabe geändert", output)
        self.assertIn("packages/app/package.json", approval.call_args.kwargs["resource"])
        subprocess_run.assert_not_called()

    def test_yarn_classic_uses_frozen_lock_and_skips_scripts_by_default(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text(
            json.dumps({"name": "demo", "packageManager": "yarn@1.22.22"}),
            encoding="utf-8",
        )
        (root / "yarn.lock").write_text("# yarn lockfile v1\n", encoding="utf-8")

        with patch("dependency_installation.shutil.which", return_value="C:/node/yarn.cmd"):
            with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "installed"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(workspace, "dependency_installation", {
                        "ecosystem": "yarn",
                    })

        self.assertTrue(ok, output)
        self.assertEqual(subprocess_run.call_args.args[0][-3:], [
            "install", "--frozen-lockfile", "--ignore-scripts",
        ])
        self.assertIn("yarn.lock", approval.call_args.kwargs["resource"])

    def test_yarn_modern_uses_immutable_lock_and_skips_build_scripts_by_default(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text(
            json.dumps({"name": "demo", "packageManager": "yarn@4.14.0"}),
            encoding="utf-8",
        )
        (root / "yarn.lock").write_text(
            "__metadata:\n  version: 8\n  cacheKey: 10c0\n", encoding="utf-8",
        )

        with patch("dependency_installation.shutil.which", return_value="C:/node/yarn.cmd"):
            with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "installed"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(workspace, "dependency_installation", {
                        "ecosystem": "yarn",
                    })

        self.assertTrue(ok, output)
        self.assertEqual(subprocess_run.call_args.args[0][-3:], [
            "install", "--immutable", "--mode=skip-build",
        ])
        self.assertIn("yarn.lock", approval.call_args.kwargs["resource"])

    def test_yarn_rejects_unknown_lock_format_before_approval(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text(json.dumps({"name": "demo"}), encoding="utf-8")
        (root / "yarn.lock").write_text("not a supported Yarn lockfile\n", encoding="utf-8")

        with patch("lab_approval.APPROVALS.request") as approval:
            with patch("dependency_installation.subprocess.run") as subprocess_run:
                ok, output = run_tool(workspace, "dependency_installation", {
                    "ecosystem": "yarn",
                })

        self.assertFalse(ok)
        self.assertIn("Yarn-Version", output)
        approval.assert_not_called()
        subprocess_run.assert_not_called()

    def test_go_download_uses_a_staged_locked_module_and_preserves_workspace_files(self):
        root, workspace = self._workspace()
        go_mod = root / "go.mod"
        go_sum = root / "go.sum"
        go_mod.write_text(
            "module example.test/app\n\ngo 1.24.0\n\nrequire example.test/lib v1.2.3\n",
            encoding="utf-8",
        )
        go_sum.write_text(
            "example.test/lib v1.2.3 h1:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\n",
            encoding="utf-8",
        )
        original_mod, original_sum = go_mod.read_bytes(), go_sum.read_bytes()
        preflight = SimpleNamespace(
            returncode=0, stdout=json.dumps({"Module": {"Path": "example.test/app"}, "Require": [], "Replace": None}),
            stderr="",
        )
        calls = []

        def fake_runner(argv, *, cwd, env, **_kwargs):
            stage = Path(cwd)
            calls.append((list(argv), stage, stage.joinpath("go.mod").is_file(), stage.joinpath("go.sum").is_file()))
            return SimpleNamespace(returncode=0, stdout="downloaded", stderr="")

        with patch("dependency_installation.shutil.which", return_value="C:/go/bin/go.exe"):
            with patch("dependency_installation.subprocess.run", return_value=preflight):
                with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                    with patch("tools._run_subprocess_cancellable", side_effect=fake_runner):
                        ok, output = run_tool(workspace, "dependency_installation", {"ecosystem": "go"})

        self.assertTrue(ok, output)
        self.assertEqual(len(calls), 1)
        argv, stage, has_mod, has_sum = calls[0]
        self.assertEqual(argv[-3:], ["mod", "download", "all"])
        self.assertNotEqual(stage, root)
        self.assertTrue(has_mod and has_sum)
        self.assertEqual(go_mod.read_bytes(), original_mod)
        self.assertEqual(go_sum.read_bytes(), original_sum)
        self.assertIn("GOTOOLCHAIN=local", approval.call_args.kwargs["resource"])
        result = json.loads(output)
        self.assertEqual(result["status"], "fetched")

    def test_go_local_replace_is_snapshotted_and_rebased_for_staged_download(self):
        root, workspace = self._workspace()
        library = root / "local-lib"
        library.mkdir()
        (library / "go.mod").write_text("module example.test/lib\ngo 1.24.0\n", encoding="utf-8")
        (root / "go.mod").write_text(
            "module example.test/app\ngo 1.24.0\n\nrequire example.test/lib v1.2.3\nreplace example.test/lib => ./local-lib\n",
            encoding="utf-8",
        )
        (root / "go.sum").write_text("", encoding="utf-8")
        preflight = SimpleNamespace(returncode=0, stdout=json.dumps({
            "Module": {"Path": "example.test/app"}, "Require": [],
            "Replace": [{"Old": {"Path": "example.test/lib"}, "New": {"Path": "./local-lib"}}],
        }), stderr="")
        calls = []
        staged_module_text = []

        def fake_runner(argv, *, cwd, env, **_kwargs):
            calls.append((list(argv), Path(cwd)))
            if argv[1:3] == ["mod", "edit"]:
                replacement = next(item for item in argv if item.startswith("-replace=example.test/lib="))
                absolute_target = replacement.split("=", 1)[1]
                staged = Path(cwd, "go.mod")
                staged.write_text(
                    staged.read_text(encoding="utf-8").replace(
                        "replace example.test/lib => ./local-lib",
                        "replace example.test/lib => " + absolute_target,
                    ),
                    encoding="utf-8",
                )
            elif argv[-3:] == ["mod", "download", "all"]:
                staged_module_text.append(Path(cwd, "go.mod").read_text(encoding="utf-8"))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("dependency_installation.shutil.which", return_value="C:/go/bin/go.exe"):
            with patch("dependency_installation.subprocess.run", return_value=preflight):
                with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                    with patch("tools._run_subprocess_cancellable", side_effect=fake_runner):
                        ok, output = run_tool(workspace, "dependency_installation", {"ecosystem": "go"})

        self.assertTrue(ok, output)
        self.assertEqual(len(calls), 2)
        self.assertTrue(any(item.startswith("-replace=example.test/lib=") for item in calls[0][0]))
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertIn(str(library.resolve()), staged_module_text[0])
        self.assertTrue(any("local-lib/go.mod" in item for item in approval.call_args.kwargs["resource"].splitlines()))

    def test_go_download_rejects_temporary_lock_updates_without_touching_workspace(self):
        root, workspace = self._workspace()
        go_mod = root / "go.mod"
        go_sum = root / "go.sum"
        go_mod.write_text("module example.test/app\ngo 1.24.0\n", encoding="utf-8")
        go_sum.write_text("", encoding="utf-8")
        original_mod, original_sum = go_mod.read_bytes(), go_sum.read_bytes()
        preflight = SimpleNamespace(returncode=0, stdout=json.dumps({"Replace": None}), stderr="")

        def fake_runner(argv, *, cwd, **_kwargs):
            if argv[-3:] == ["mod", "download", "all"]:
                Path(cwd, "go.sum").write_text(
                    "example.test/lib v1.2.3 h1:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\n",
                    encoding="utf-8",
                )
            return SimpleNamespace(returncode=0, stdout="downloaded", stderr="")

        with patch("dependency_installation.shutil.which", return_value="C:/go/bin/go.exe"):
            with patch("dependency_installation.subprocess.run", return_value=preflight):
                with patch("lab_approval.APPROVALS.request", return_value=True):
                    with patch("tools._run_subprocess_cancellable", side_effect=fake_runner):
                        ok, output = run_tool(workspace, "dependency_installation", {"ecosystem": "go"})

        self.assertFalse(ok)
        self.assertIn("go.sum", output)
        self.assertEqual(go_mod.read_bytes(), original_mod)
        self.assertEqual(go_sum.read_bytes(), original_sum)

    def test_go_proxy_change_while_waiting_for_approval_aborts_download(self):
        root, workspace = self._workspace()
        (root / "go.mod").write_text("module example.test/app\ngo 1.24.0\n", encoding="utf-8")
        (root / "go.sum").write_text("", encoding="utf-8")
        preflight = SimpleNamespace(returncode=0, stdout=json.dumps({"Replace": None}), stderr="")

        def change_proxy(**_kwargs):
            os.environ["GOPROXY"] = "https://proxy-two.example.test"
            return True

        with patch.dict(os.environ, {"GOPROXY": "https://proxy-one.example.test"}):
            with patch("dependency_installation.shutil.which", return_value="C:/go/bin/go.exe"):
                with patch("dependency_installation.subprocess.run", return_value=preflight):
                    with patch("lab_approval.APPROVALS.request", side_effect=change_proxy) as approval:
                        with patch("tools._run_subprocess_cancellable") as runner:
                            ok, output = run_tool(workspace, "dependency_installation", {"ecosystem": "go"})

        self.assertFalse(ok)
        self.assertIn("Paketquellen", output)
        self.assertIn("proxy-one.example.test", approval.call_args.kwargs["resource"])
        runner.assert_not_called()

    def test_swiftpm_download_uses_locked_versions_and_tracks_registry_config(self):
        root, workspace = self._workspace()
        package_file = root / "Package.swift"
        package_file.write_text(
            '// swift-tools-version: 6.0\nimport PackageDescription\nlet package = Package(name: "demo")\n',
            encoding="utf-8",
        )
        resolved = root / "Package.resolved"
        resolved.write_text(json.dumps({
            "originHash": "a" * 40,
            "pins": [{"identity": "demo-dep", "kind": "remoteSourceControl",
                      "location": "https://github.com/example/demo-dep.git",
                      "state": {"revision": "b" * 40, "version": "1.2.3"}}],
            "version": 3,
        }), encoding="utf-8")
        registries = root / ".swiftpm" / "configuration" / "registries.json"
        registries.parent.mkdir(parents=True)
        registries.write_text('{"registries":{"https://packages.example.test":{"supportsAvailability":true}}}', encoding="utf-8")

        with patch("dependency_installation.shutil.which", return_value="C:/swift/bin/swift.exe"):
            with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
                with patch("dependency_installation.subprocess.run") as subprocess_run:
                    subprocess_run.return_value.returncode = 0
                    subprocess_run.return_value.stdout = "resolved"
                    subprocess_run.return_value.stderr = ""
                    ok, output = run_tool(workspace, "dependency_installation", {"ecosystem": "swiftpm"})

        self.assertTrue(ok, output)
        argv = subprocess_run.call_args.args[0]
        self.assertEqual(argv[-4:], ["--package-path", str(root), "resolve", "--force-resolved-versions"])
        self.assertIn("Package.swift", approval.call_args.kwargs["resource"])
        self.assertIn("registries.json", approval.call_args.kwargs["resource"])
        self.assertIn("github.com", output)
        self.assertIn("packages.example.test", output)
        self.assertIn("ausführbares Manifest", output)

    def test_swiftpm_requires_a_valid_resolved_file_before_approval(self):
        root, workspace = self._workspace()
        (root / "Package.swift").write_text('// swift-tools-version: 6.0\n', encoding="utf-8")
        (root / "Package.resolved").write_text('{"pins":[]}', encoding="utf-8")

        with patch("lab_approval.APPROVALS.request") as approval:
            with patch("dependency_installation.subprocess.run") as subprocess_run:
                ok, output = run_tool(workspace, "dependency_installation", {"ecosystem": "swiftpm"})

        self.assertFalse(ok)
        self.assertIn("version", output)
        approval.assert_not_called()
        subprocess_run.assert_not_called()

    def test_approval_plan_never_silently_truncates_security_relevant_tail(self):
        root = Path(tempfile.gettempdir()).resolve()
        plan = {
            "root": root,
            "directory": root,
            "ecosystem": "npm",
            "manifest_paths": [root / "package.json"],
            "lock_paths": [root / "package-lock.json"],
            "project_source_config_paths": [],
            "ambient_source_config_paths": [],
            "sources": ["https://registry.npmjs.org"],
            "argv": ["C:/node/npm.cmd", "ci"],
            "writes": ["node_modules/", "npm-Cache"],
            "notes": ["lange Notiz " + "x" * 7000],
            "snapshot": "a" * 64,
            "environment_source_snapshot": "b" * 64,
            "allow_build_scripts": False,
        }

        with self.assertRaisesRegex(ValueError, "Freigabeplan.*vollständig"):
            _approval_resource(plan)

    def test_installation_rejects_missing_lockfile_before_asking_for_approval(self):
        root, workspace = self._workspace()
        (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")

        with patch("lab_approval.APPROVALS.request") as approval:
            with patch("dependency_installation.subprocess.run") as subprocess_run:
                ok, output = run_tool(
                    workspace, "dependency_installation", {"ecosystem": "npm"},
                )

        self.assertFalse(ok)
        self.assertIn("package-lock.json", output)
        approval.assert_not_called()
        subprocess_run.assert_not_called()

    def test_maven_wrapper_uses_pinned_go_offline_goal_and_reports_unlocked_resolution(self):
        root, workspace = self._workspace()
        (root / "pom.xml").write_text(
            "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
            "<artifactId>demo</artifactId><version>1.0</version></project>",
            encoding="utf-8",
        )
        wrapper = root / "mvnw.cmd"
        wrapper.write_text("@echo off\n", encoding="utf-8")
        wrapper_properties = root / ".mvn" / "wrapper" / "maven-wrapper.properties"
        wrapper_properties.parent.mkdir(parents=True)
        wrapper_properties.write_text(
            "distributionUrl=https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/3.9.9/apache-maven-3.9.9-bin.zip\n",
            encoding="utf-8",
        )
        calls = []

        def fake_runner(argv, **kwargs):
            calls.append((list(argv), kwargs))
            return SimpleNamespace(returncode=0, stdout="Resolved", stderr="")

        with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
            with patch("tools._run_subprocess_cancellable", side_effect=fake_runner):
                ok, output = run_tool(
                    workspace, "dependency_installation", {"ecosystem": "maven"},
                )

        self.assertTrue(ok, output)
        self.assertEqual(len(calls), 1)
        argv = calls[0][0]
        self.assertIn("mvnw.cmd", " ".join(argv))
        self.assertIn("-C", argv)
        self.assertIn("org.apache.maven.plugins:maven-dependency-plugin:3.11.0:go-offline", argv)
        self.assertIn("kein Lockfile", approval.call_args.kwargs["resource"])
        self.assertIn("kein natives dependency-lockfile", approval.call_args.kwargs["resource"].casefold())
        self.assertIn("versionsbereichen", approval.call_args.kwargs["resource"].casefold())
        self.assertFalse(calls[0][1]["shell"])
        self.assertEqual(json.loads(output)["status"], "resolved_unlocked")

    def test_gradle_wrapper_requires_lock_and_verification_files_and_resolves_all_configs(self):
        root, workspace = self._workspace()
        (root / "settings.gradle.kts").write_text('rootProject.name = "demo"\n', encoding="utf-8")
        (root / "build.gradle.kts").write_text("plugins { java }\n", encoding="utf-8")
        (root / "gradlew.bat").write_text("@echo off\r\n", encoding="utf-8")
        wrapper_properties = root / "gradle" / "wrapper" / "gradle-wrapper.properties"
        wrapper_properties.parent.mkdir(parents=True)
        wrapper_properties.write_text(
            "distributionUrl=https\\://services.gradle.org/distributions/gradle-9.2-bin.zip\n",
            encoding="utf-8",
        )
        (root / "gradle.lockfile").write_text("org.example:library:1.2.3=runtimeClasspath\n", encoding="utf-8")
        verification = root / "gradle" / "verification-metadata.xml"
        verification.parent.mkdir(exist_ok=True)
        verification.write_text(
            '<?xml version="1.0" encoding="UTF-8"?><verification-metadata '
            'xmlns="https://schema.gradle.org/dependency-verification"><configuration/>'
            '</verification-metadata>',
            encoding="utf-8",
        )
        observed_script = []

        def fake_runner(argv, **kwargs):
            init_index = next(index for index, value in enumerate(argv) if value == "--init-script")
            script_path = Path(argv[init_index + 1])
            observed_script.append(script_path.read_text(encoding="utf-8"))
            self.assertTrue(script_path.is_file())
            return SimpleNamespace(returncode=0, stdout="Resolved", stderr="")

        with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
            with patch("tools._run_subprocess_cancellable", side_effect=fake_runner):
                ok, output = run_tool(
                    workspace, "dependency_installation", {"ecosystem": "gradle"},
                )

        self.assertTrue(ok, output)
        self.assertEqual(len(observed_script), 1)
        self.assertIn("LockMode.STRICT", observed_script[0])
        self.assertIn("lockAllConfigurations", observed_script[0])
        self.assertIn("canBeResolved", observed_script[0])
        self.assertIn("--dependency-verification=strict", approval.call_args.kwargs["resource"])
        self.assertIn("gradle.lockfile", approval.call_args.kwargs["resource"])
        self.assertIn("verification-metadata.xml", approval.call_args.kwargs["resource"])
        self.assertIn("Build-, Settings-, Plugin- und Init-Skripte", approval.call_args.kwargs["resource"])
        self.assertFalse(list(Path(tempfile.gettempdir()).glob("infliction-gradle-*.init.gradle")))
        self.assertEqual(json.loads(output)["status"], "resolved_verified")

    def test_gradle_install_without_verification_metadata_reports_unverified_resolution(self):
        root, workspace = self._workspace()
        (root / "settings.gradle").write_text("rootProject.name = 'demo'\n", encoding="utf-8")
        (root / "build.gradle").write_text("plugins { id 'java' }\n", encoding="utf-8")
        (root / "gradlew.bat").write_text("@echo off\r\n", encoding="utf-8")
        (root / "gradle.lockfile").write_text("", encoding="utf-8")
        with patch("lab_approval.APPROVALS.request", return_value=True) as approval:
            with patch("tools._run_subprocess_cancellable", return_value=SimpleNamespace(
                returncode=0, stdout="Resolved", stderr="",
            )) as runner:
                ok, output = run_tool(
                    workspace, "dependency_installation", {"ecosystem": "gradle"},
                )
        self.assertTrue(ok, output)
        self.assertNotIn("--dependency-verification=strict", approval.call_args.kwargs["resource"])
        self.assertIn("Prüfsummen werden nicht projektseitig verifiziert", approval.call_args.kwargs["resource"])
        self.assertEqual(json.loads(output)["status"], "resolved_locked")
        self.assertEqual(runner.call_count, 1)

    def test_maven_pom_change_while_waiting_for_approval_aborts(self):
        root, workspace = self._workspace()
        pom = root / "pom.xml"
        pom.write_text(
            "<project><modelVersion>4.0.0</modelVersion><artifactId>demo</artifactId></project>",
            encoding="utf-8",
        )
        (root / "mvnw.cmd").write_text("@echo off\n", encoding="utf-8")

        def mutate_pom(**_kwargs):
            pom.write_text(
                "<project><modelVersion>4.0.0</modelVersion><artifactId>changed</artifactId></project>",
                encoding="utf-8",
            )
            return True

        with patch("lab_approval.APPROVALS.request", side_effect=mutate_pom):
            with patch("tools._run_subprocess_cancellable") as runner:
                ok, output = run_tool(
                    workspace, "dependency_installation", {"ecosystem": "maven"},
                )
        self.assertFalse(ok)
        self.assertIn("geändert", output)
        runner.assert_not_called()

    def test_gradle_build_script_change_while_waiting_for_approval_aborts(self):
        root, workspace = self._workspace()
        settings = root / "settings.gradle"
        settings.write_text("rootProject.name = 'demo'\n", encoding="utf-8")
        (root / "build.gradle").write_text("plugins { id 'java' }\n", encoding="utf-8")
        (root / "gradlew.bat").write_text("@echo off\r\n", encoding="utf-8")

        def mutate_settings(**_kwargs):
            settings.write_text("rootProject.name = 'changed'\n", encoding="utf-8")
            return True

        with patch("lab_approval.APPROVALS.request", side_effect=mutate_settings):
            with patch("tools._run_subprocess_cancellable") as runner:
                ok, output = run_tool(
                    workspace, "dependency_installation", {"ecosystem": "gradle"},
                )
        self.assertFalse(ok)
        self.assertIn("geändert", output)
        runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
