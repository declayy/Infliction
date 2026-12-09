from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import (
    MAX_TOOL_RESULT, READONLY_PARALLEL_TOOLS, TOOL_FUNCS, TOOL_SCHEMAS, Workspace, run_tool,
)
from analysis_policy import READONLY_ANALYSIS_TOOLS
from dependency_resolution import _MAX_RESULT_CHARS, _result_json


class DependencyResolutionTests(unittest.TestCase):
    def _workspace(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Path(temp.name), Workspace(temp.name)

    def test_resolves_nested_npm_versions_to_the_nearest_locked_package(self):
        root, workspace = self._workspace()
        lock = {
            "name": "demo",
            "version": "1.0.0",
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "demo", "version": "1.0.0", "dependencies": {
                    "alpha": "^1", "beta": "^1",
                }},
                "node_modules/alpha": {"version": "1.0.0", "dependencies": {"shared": "^1"}},
                "node_modules/beta": {"version": "1.0.0", "dependencies": {"shared": "^2"}},
                "node_modules/alpha/node_modules/shared": {"version": "1.8.0"},
                "node_modules/beta/node_modules/shared": {"version": "2.4.0"},
            },
        }
        (root / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")

        ok, output = run_tool(workspace, "dependency_resolution", {"limit": 50})

        self.assertTrue(ok, output)
        result = json.loads(output)
        self.assertEqual(result["resolution_status"], "resolved")
        self.assertEqual(result["resolution_basis"], "existing_lockfile_or_sbom")
        self.assertFalse(result["fresh_resolution_performed"])
        by_id = {node["id"]: node for node in result["packages"]}
        edges = {(edge["from_name"], edge["name"]): edge for edge in result["edges"]}
        self.assertEqual(by_id[edges[("alpha", "shared")]["to"]]["version"], "1.8.0")
        self.assertEqual(by_id[edges[("beta", "shared")]["to"]]["version"], "2.4.0")
        self.assertEqual(result["direct_dependency_count"], 2)
        self.assertEqual(result["transitive_dependency_count"], 2)

    def test_resolves_legacy_npm_lock_v1_nested_dependency_tree(self):
        root, workspace = self._workspace()
        lock = {
            "name": "demo",
            "version": "1.0.0",
            "lockfileVersion": 1,
            "dependencies": {
                "alpha": {
                    "version": "1.0.0",
                    "requires": {"shared": "^1.0.0"},
                    "dependencies": {"shared": {"version": "1.8.0"}},
                },
            },
        }
        (root / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")

        ok, output = run_tool(workspace, "dependency_resolution", {})

        self.assertTrue(ok, output)
        result = json.loads(output)
        self.assertEqual(result["resolution_status"], "resolved")
        self.assertEqual(result["direct_dependency_count"], 1)
        self.assertEqual(result["transitive_dependency_count"], 1)
        packages = {node["id"]: node for node in result["packages"]}
        shared_edge = next(edge for edge in result["edges"] if edge["name"] == "shared")
        self.assertEqual(packages[shared_edge["to"]]["version"], "1.8.0")

    def test_dependency_resolution_pages_large_graphs_and_rejects_stale_snapshot(self):
        root, workspace = self._workspace()
        lock = {
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "demo", "version": "1.0.0", "dependencies": {"a": "1", "b": "1"}},
                "node_modules/a": {"version": "1.0.0", "dependencies": {"shared": "1"}},
                "node_modules/b": {"version": "1.0.0", "dependencies": {"shared": "2"}},
                "node_modules/a/node_modules/shared": {"version": "1.0.0"},
                "node_modules/b/node_modules/shared": {"version": "2.0.0"},
            },
        }
        lock_path = root / "package-lock.json"
        lock_path.write_text(json.dumps(lock), encoding="utf-8")

        ok, first_text = run_tool(workspace, "dependency_resolution", {
            "limit": 2, "package_offset": 0, "edge_offset": 0,
        })
        self.assertTrue(ok, first_text)
        first = json.loads(first_text)
        self.assertTrue(first["packages_truncated"])
        self.assertTrue(first["edges_truncated"])
        self.assertEqual(len(first["packages"]), 2)
        self.assertEqual(len(first["edges"]), 2)

        ok, second_text = run_tool(workspace, "dependency_resolution", {
            "limit": 2,
            "package_offset": first["next_package_offset"],
            "edge_offset": first["next_edge_offset"],
            "snapshot": first["snapshot"],
        })
        self.assertTrue(ok, second_text)
        second = json.loads(second_text)
        self.assertNotEqual(first["packages"][0]["id"], second["packages"][0]["id"])

        lock["packages"]["node_modules/a"]["version"] = "1.1.0"
        lock_path.write_text(json.dumps(lock), encoding="utf-8")
        ok, stale_text = run_tool(workspace, "dependency_resolution", {
            "snapshot": first["snapshot"],
        })
        self.assertTrue(ok)
        self.assertIn("snapshot_changed", stale_text)
        self.assertFalse(json.loads(stale_text)["success"])

    def test_dependency_resolution_pages_source_and_issue_evidence(self):
        root, workspace = self._workspace()
        for index in range(10):
            folder = root / f"project-{index:02d}"
            folder.mkdir()
            (folder / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3}), encoding="utf-8")
            (folder / "yarn.lock").write_text(f"# unsupported {index}\n", encoding="utf-8")

        ok, first_text = run_tool(workspace, "dependency_resolution", {"limit": 2})
        self.assertTrue(ok, first_text)
        first = json.loads(first_text)
        self.assertEqual(len(first["sources"]), 2)
        self.assertEqual(len(first["issues"]), 2)
        self.assertEqual(len(first["unsupported_sources"]), 2)
        self.assertTrue(first["sources_truncated"])
        self.assertTrue(first["issues_truncated"])
        self.assertTrue(first["unsupported_sources_truncated"])

        ok, second_text = run_tool(workspace, "dependency_resolution", {
            "limit": 2,
            "source_offset": first["next_source_offset"],
            "issue_offset": first["next_issue_offset"],
            "unsupported_source_offset": first["next_unsupported_source_offset"],
            "snapshot": first["snapshot"],
        })
        self.assertTrue(ok, second_text)
        second = json.loads(second_text)
        self.assertNotEqual(first["sources"][0]["source_file"], second["sources"][0]["source_file"])
        self.assertNotEqual(first["issues"][0], second["issues"][0])
        self.assertNotEqual(first["unsupported_sources"][0]["source_file"],
                            second["unsupported_sources"][0]["source_file"])

    def test_snapshot_changes_when_an_unsupported_lockfile_changes(self):
        root, workspace = self._workspace()
        lock_path = root / "yarn.lock"
        lock_path.write_text('left-pad@^1.0.0:\n  version "1.0.0"\n', encoding="utf-8")

        ok, first_text = run_tool(workspace, "dependency_resolution", {})
        self.assertTrue(ok, first_text)
        first = json.loads(first_text)
        self.assertEqual(first["resolution_status"], "partial")

        lock_path.write_text('left-pad@^1.0.0:\n  version "1.0.1"\n', encoding="utf-8")
        ok, stale_text = run_tool(workspace, "dependency_resolution", {
            "snapshot": first["snapshot"],
        })

        self.assertTrue(ok, stale_text)
        self.assertFalse(json.loads(stale_text)["success"])
        self.assertEqual(json.loads(stale_text)["error"], "snapshot_changed")

    def test_selecting_an_unsupported_lockfile_reports_its_actual_format(self):
        root, workspace = self._workspace()
        lock_path = root / "pnpm-lock.yaml"
        lock_path.write_text("lockfileVersion: '9.0'\n", encoding="utf-8")

        ok, output = run_tool(workspace, "dependency_resolution", {"path": "pnpm-lock.yaml"})

        self.assertTrue(ok, output)
        result = json.loads(output)
        self.assertEqual(result["resolution_status"], "partial")
        self.assertEqual(result["unsupported_sources"], [
            {"source_file": "pnpm-lock.yaml", "status": "unsupported"},
        ])
        self.assertTrue(result["snapshot"])

    def test_imports_cyclonedx_dependency_edges_without_inventing_missing_targets(self):
        root, workspace = self._workspace()
        bom = {
            "bomFormat": "CycloneDX",
            "specVersion": "1.5",
            "metadata": {"component": {"type": "application", "bom-ref": "root", "name": "demo", "version": "1"}},
            "components": [
                {"type": "library", "bom-ref": "pkg:a@1", "name": "a", "version": "1"},
                {"type": "library", "bom-ref": "pkg:b@2", "name": "b", "version": "2"},
            ],
            "dependencies": [
                {"ref": "root", "dependsOn": ["pkg:a@1"]},
                {"ref": "pkg:a@1", "dependsOn": ["pkg:b@2", "missing-ref"]},
            ],
        }
        (root / "bom.json").write_text(json.dumps(bom), encoding="utf-8")

        ok, output = run_tool(workspace, "dependency_resolution", {})

        self.assertTrue(ok, output)
        result = json.loads(output)
        self.assertEqual(result["resolution_status"], "partial")
        self.assertEqual(result["unresolved_edge_count"], 1)
        self.assertTrue(any(edge["to"] is None and edge["name"] == "missing-ref"
                            for edge in result["edges"]))

    def test_resolves_uv_lock_graph_and_keeps_environment_markers(self):
        root, workspace = self._workspace()
        (root / "uv.lock").write_text(
            '''version = 1
requires-python = ">=3.11"

[[package]]
name = "demo"
version = "0.1.0"
source = { editable = "." }
dependencies = [
    { name = "httpx", version = "0.27.2", source = { registry = "https://pypi.org/simple" } },
]

[[package]]
name = "httpx"
version = "0.27.2"
source = { registry = "https://pypi.org/simple" }
dependencies = [
    { name = "anyio", version = "4.4.0", source = { registry = "https://pypi.org/simple" }, marker = "sys_platform == 'win32'" },
]

[[package]]
name = "anyio"
version = "4.4.0"
source = { registry = "https://pypi.org/simple" }
''', encoding="utf-8")

        ok, output = run_tool(workspace, "dependency_resolution", {})

        self.assertTrue(ok, output)
        result = json.loads(output)
        self.assertEqual(result["resolution_status"], "resolved")
        self.assertEqual(result["direct_dependency_count"], 1)
        self.assertEqual(result["transitive_dependency_count"], 1)
        marker_edge = next(edge for edge in result["edges"] if edge["name"] == "anyio")
        self.assertEqual(marker_edge["marker"], "sys_platform == 'win32'")
        self.assertEqual(marker_edge["to"], next(node["id"] for node in result["packages"]
                                                  if node["name"] == "anyio"))

    def test_resolves_cargo_lock_package_identifiers_and_workspace_roots(self):
        root, workspace = self._workspace()
        (root / "Cargo.lock").write_text(
            '''version = 4

[[package]]
name = "demo"
version = "0.1.0"
dependencies = ["serde 1.0.193 (registry+https://github.com/rust-lang/crates.io-index)"]

[[package]]
name = "serde"
version = "1.0.193"
source = "registry+https://github.com/rust-lang/crates.io-index"
dependencies = ["serde_core 1.0.193 (registry+https://github.com/rust-lang/crates.io-index)"]

[[package]]
name = "serde_core"
version = "1.0.193"
source = "registry+https://github.com/rust-lang/crates.io-index"
''', encoding="utf-8")

        ok, output = run_tool(workspace, "dependency_resolution", {})

        self.assertTrue(ok, output)
        result = json.loads(output)
        self.assertEqual(result["resolution_status"], "resolved")
        self.assertEqual(result["direct_dependency_count"], 1)
        self.assertEqual(result["transitive_dependency_count"], 1)
        edges = {(edge["from_name"], edge["name"]): edge for edge in result["edges"]}
        packages = {node["id"]: node for node in result["packages"]}
        self.assertEqual(packages[edges[("demo", "serde")]["to"]]["version"], "1.0.193")
        self.assertEqual(packages[edges[("serde", "serde_core")]["to"]]["version"], "1.0.193")

    def test_resolves_nuget_assets_per_target_framework(self):
        root, workspace = self._workspace()
        assets = {
            "version": 3,
            "targets": {
                "net8.0": {
                    "Demo/1.0.0": {"type": "project", "dependencies": {"Newtonsoft.Json": "13.0.3"}},
                    "Newtonsoft.Json/13.0.3": {"type": "package", "dependencies": {"System.Runtime": "7.0.0"}},
                    "System.Runtime/7.0.0": {"type": "package"},
                },
            },
            "libraries": {
                "Demo/1.0.0": {"type": "project"},
                "Newtonsoft.Json/13.0.3": {"type": "package"},
                "System.Runtime/7.0.0": {"type": "package"},
            },
            "project": {
                "restore": {"projectName": "Demo", "projectVersion": "1.0.0"},
                "frameworks": {"net8.0": {"dependencies": {
                    "Newtonsoft.Json": {"target": "Package", "version": "[13.0.3, )"},
                }}},
            },
        }
        (root / "obj").mkdir()
        (root / "obj" / "project.assets.json").write_text(json.dumps(assets), encoding="utf-8")

        ok, output = run_tool(workspace, "dependency_resolution", {})

        self.assertTrue(ok, output)
        result = json.loads(output)
        self.assertEqual(result["resolution_status"], "resolved")
        self.assertEqual(result["direct_dependency_count"], 1)
        self.assertEqual(result["transitive_dependency_count"], 1)
        self.assertEqual({package.get("target_framework") for package in result["packages"]}, {"net8.0"})
        self.assertEqual({edge.get("target_framework") for edge in result["edges"]}, {"net8.0"})
        direct_edge = next(edge for edge in result["edges"] if edge["direct"])
        self.assertEqual(direct_edge["requested"], "[13.0.3, )")

    def test_nuget_assets_without_root_metadata_are_reported_as_partial(self):
        root, workspace = self._workspace()
        assets = {
            "version": 3,
            "targets": {"net8.0": {"Example/1.0.0": {"type": "package"}}},
            "libraries": {"Example/1.0.0": {"type": "package"}},
            "project": {"restore": {"projectName": "Demo", "projectVersion": "1.0.0"}, "frameworks": {}},
        }
        (root / "obj").mkdir()
        (root / "obj" / "project.assets.json").write_text(json.dumps(assets), encoding="utf-8")

        ok, output = run_tool(workspace, "dependency_resolution", {})

        self.assertTrue(ok, output)
        result = json.loads(output)
        self.assertEqual(result["resolution_status"], "partial")
        self.assertTrue(any("root dependency" in issue.casefold() for issue in result["issues"]))

    def test_tool_is_registered_read_only_and_returns_bounded_json(self):
        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item["function"]["name"] == "dependency_resolution")
        self.assertIn("path", schema["parameters"]["properties"])
        for offset in ("issue_offset", "source_offset", "unsupported_source_offset"):
            self.assertIn(offset, schema["parameters"]["properties"])
        self.assertIn("dependency_resolution", TOOL_FUNCS)
        self.assertIn("dependency_resolution", READONLY_ANALYSIS_TOOLS)
        self.assertIn("dependency_resolution", READONLY_PARALLEL_TOOLS)
        with tempfile.TemporaryDirectory() as temp:
            ok, output = run_tool(Workspace(temp), "dependency_resolution", {})
        self.assertTrue(ok, output)
        self.assertLess(len(output), MAX_TOOL_RESULT)
        self.assertEqual(json.loads(output)["resolution_status"], "unresolved")

    def test_graph_response_truncates_large_diagnostics_to_its_output_budget(self):
        result = {
            "success": True, "workspace": "w" * 2_000, "resolution_status": "partial",
            "snapshot": "a" * 64, "sources_total": 20,
            "sources": [{"source_file": "s" * 2_000, "format": "f" * 500,
                         "ecosystem": "e" * 200, "status": "partial"} for _ in range(20)],
            "sources_truncated": False, "packages_total": 0, "edges_total": 0,
            "direct_dependency_count": 0, "transitive_dependency_count": 0,
            "unresolved_edge_count": 0, "package_offset": 0, "edge_offset": 0,
            "packages": [], "edges": [], "packages_truncated": False,
            "edges_truncated": False, "next_package_offset": None,
            "next_edge_offset": None, "issues": ["i" * 1_000 for _ in range(20)],
            "issues_total": 20, "unsupported_sources": [], "scan_incomplete": False,
            "network_used": False, "project_files_modified": False,
        }

        output = _result_json(result)

        self.assertLessEqual(len(output), _MAX_RESULT_CHARS)
        self.assertTrue(json.loads(output)["issues_truncated"])


if __name__ == "__main__":
    unittest.main()
