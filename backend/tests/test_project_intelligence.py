import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from agent import Agent
import project_intelligence
from tools import Workspace, run_tool


def test_inventory_reports_language_manifests_and_incomplete_scan():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "app.py").write_text("print('hello')", encoding="utf-8")
        (root / "package.json").write_text("{}", encoding="utf-8")
        (root / "package-lock.json").write_text("{}", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["language_file_counts"]["Python"] == 1
        assert {m["path"] for m in result["manifests"]} == {"package.json", "package-lock.json"}
        assert next(m for m in result["manifests"] if m["path"] == "package.json")["tool"] == "Node package manifest"
        assert result["scan_complete"]
        ok, raw = run_tool(Workspace(temp), "project_inventory", {"limit": 1})
        assert ok, raw
        limited = json.loads(raw)
        assert limited["scan_complete"] is False
        assert limited["content_detection_complete"] is False


def test_workspace_graph_finds_node_members_internal_edges_and_build_order():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text(
            json.dumps({"name": "root", "private": True, "workspaces": ["packages/*"]}),
            encoding="utf-8",
        )
        core = root / "packages" / "core"
        app = root / "packages" / "app"
        core.mkdir(parents=True)
        app.mkdir(parents=True)
        (core / "package.json").write_text(
            json.dumps({"name": "@sample/core", "version": "1.0.0"}),
            encoding="utf-8",
        )
        (app / "package.json").write_text(
            json.dumps({
                "name": "@sample/app",
                "version": "1.0.0",
                "dependencies": {"@sample/core": "workspace:^"},
            }),
            encoding="utf-8",
        )
        nested = root / "packages" / "group" / "nested"
        nested.mkdir(parents=True)
        (nested / "package.json").write_text(
            json.dumps({"name": "@sample/nested"}), encoding="utf-8",
        )

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {"build_order_limit": 1})
        assert ok, raw
        result = json.loads(raw)
        assert result["workspace_coverage_complete"]
        assert result["workspace_roots"][0]["path"] == "."
        assert {member["path"] for member in result["members"]} == {
            "packages/app", "packages/core",
        }
        assert result["dependencies"] == [{
            "from": "packages/app", "to": "packages/core",
            "ecosystem": "Node.js", "name": "@sample/core",
            "requirement": "workspace:^", "source_kind": "workspace",
            "workspace_root": ".",
            "manifest": "packages/app/package.json", "resolution": "confirmed",
            "basis": "workspace:-Abhaengigkeitsprotokoll und expliziter Workspace-Mitgliedsname",
        }]
        assert result["build_order"] == ["packages/core"]
        assert result["build_order_count"] == 2
        assert result["build_order_truncated"]
        assert result["build_order_complete"]

        next_ok, next_raw = run_tool(Workspace(temp), "workspace_graph", {
            "build_order_offset": result["next_build_order_offset"],
            "build_order_limit": 1,
            "snapshot": result["workspace_snapshot"],
        })
        assert next_ok, next_raw
        next_result = json.loads(next_raw)
        assert next_result["build_order"] == ["packages/app"]
        assert not next_result["build_order_truncated"]


def test_workspace_graph_rejects_dependency_pages_after_manifest_changes():
    import os

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text(
            json.dumps({"private": True, "workspaces": ["packages/*"]}),
            encoding="utf-8",
        )
        package = root / "packages" / "app"
        package.mkdir(parents=True)
        manifest = package / "package.json"
        manifest.write_text(
            json.dumps({"name": "app", "dependencies": {"lib-a": "workspace:^", "lib-b": "workspace:^"}}),
            encoding="utf-8",
        )
        for name in ("lib-a", "lib-b"):
            member = root / "packages" / name
            member.mkdir()
            (member / "package.json").write_text(json.dumps({"name": name}), encoding="utf-8")
        original_stat = manifest.stat()
        ok, raw = run_tool(Workspace(temp), "workspace_graph", {"dependency_limit": 1})
        assert ok, raw
        first = json.loads(raw)
        manifest.write_text(
            json.dumps({"name": "app", "dependencies": {"lib-a": "workspace:~", "lib-b": "workspace:^"}}),
            encoding="utf-8",
        )
        os.utime(manifest, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        next_ok, next_raw = run_tool(Workspace(temp), "workspace_graph", {
            "dependency_offset": 1,
            "dependency_limit": 1,
            "snapshot": first["workspace_snapshot"],
        })

    assert not next_ok
    assert "geaendert" in next_raw.casefold()


def test_workspace_graph_reports_cycles_without_claiming_build_order():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text(
            json.dumps({"private": True, "workspaces": ["packages/*"]}),
            encoding="utf-8",
        )
        for name, dependency in (("a", "b"), ("b", "a"), ("c", "c")):
            member = root / "packages" / name
            member.mkdir(parents=True)
            (member / "package.json").write_text(json.dumps({
                "name": name,
                "dependencies": {dependency: "workspace:*"},
            }), encoding="utf-8")

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {"cycle_limit": 1})
        assert ok, raw
        result = json.loads(raw)
        assert not result["build_order_complete"]
        assert result["cycle_member_candidates"] == ["packages/a"]
        assert result["cycle_member_candidate_count"] == 3
        assert result["cycle_member_candidates_truncated"]

        next_ok, next_raw = run_tool(Workspace(temp), "workspace_graph", {
            "cycle_offset": result["next_cycle_offset"],
            "cycle_limit": 1,
            "snapshot": result["workspace_snapshot"],
        })
        assert next_ok, next_raw
        next_result = json.loads(next_raw)
        assert next_result["cycle_member_candidates"] == ["packages/b"]


def test_workspace_graph_resolves_cargo_go_and_uv_workspace_members():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "Cargo.toml").write_text(
            "[workspace]\nmembers = ['crates/*']\n"
            "[workspace.dependencies]\nshared-core = { path = 'crates/core' }\n",
            encoding="utf-8",
        )
        rust_core = root / "crates" / "core"
        rust_app = root / "crates" / "app"
        rust_core.mkdir(parents=True)
        rust_app.mkdir(parents=True)
        (rust_core / "Cargo.toml").write_text(
            "[package]\nname='rust-core'\nversion='0.1.0'\n", encoding="utf-8",
        )
        (rust_app / "Cargo.toml").write_text(
            "[package]\nname='rust-app'\nversion='0.1.0'\n[dependencies]\n"
            "rust-core={package='rust-core', path='../core'}\n"
            "shared-core = { workspace = true }\n",
            encoding="utf-8",
        )
        (root / "go.work").write_text("go 1.24\nuse (\n ./go-lib\n ./go-app\n)\n", encoding="utf-8")
        go_lib = root / "go-lib"
        go_app = root / "go-app"
        go_lib.mkdir()
        go_app.mkdir()
        (go_lib / "go.mod").write_text("module example.com/lib\n\ngo 1.24\n", encoding="utf-8")
        (go_app / "go.mod").write_text(
            "module example.com/app\n\ngo 1.24\nrequire example.com/lib v1.2.3\n", encoding="utf-8",
        )
        (root / "pyproject.toml").write_text(
            "[tool.uv.sources]\npy-core = { workspace = true }\n"
            "[tool.uv.workspace]\nmembers=['python/*']\n",
            encoding="utf-8",
        )
        py_core = root / "python" / "core"
        py_app = root / "python" / "app"
        py_core.mkdir(parents=True)
        py_app.mkdir(parents=True)
        (py_core / "pyproject.toml").write_text(
            "[project]\nname='py-core'\nversion='0.1.0'\n", encoding="utf-8",
        )
        (py_app / "pyproject.toml").write_text(
            "[project]\nname='py-app'\nversion='0.1.0'\ndependencies=['py-core>=0.1']\n", encoding="utf-8",
        )

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {
            "workspace_root_limit": 1,
        })
        assert ok, raw
        result = json.loads(raw)
        assert result["workspace_coverage_complete"]
        assert result["workspace_root_count"] == 3, result["workspace_roots"]
        assert {member["path"] for member in result["members"]} == {
            "crates/app", "crates/core", "go-app", "go-lib", ".", "python/app", "python/core",
        }
        assert {(edge["from"], edge["to"]) for edge in result["dependencies"]} == {
            ("crates/app", "crates/core"), ("go-app", "go-lib"), ("python/app", "python/core"),
        }
        assert all(edge["resolution"] == "confirmed" for edge in result["dependencies"])
        assert result["build_order_complete"]
        assert result["workspace_roots_truncated"]
        next_ok, next_raw = run_tool(Workspace(temp), "workspace_graph", {
            "workspace_root_offset": result["next_workspace_root_offset"],
            "workspace_root_limit": 1,
            "snapshot": result["workspace_snapshot"],
        })
        assert next_ok, next_raw
        next_result = json.loads(next_raw)
        assert next_result["workspace_root_offset"] == 1
        assert len(next_result["workspace_roots"]) == 1


def test_uv_workspace_name_match_without_workspace_source_is_only_a_candidate():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "pyproject.toml").write_text(
            "[tool.uv.workspace]\nmembers = ['packages/*']\n", encoding="utf-8",
        )
        core = root / "packages" / "core"
        app = root / "packages" / "app"
        core.mkdir(parents=True)
        app.mkdir(parents=True)
        (core / "pyproject.toml").write_text(
            "[project]\nname='shared-lib'\nversion='1.0'\n", encoding="utf-8",
        )
        (app / "pyproject.toml").write_text(
            "[project]\nname='app'\nversion='1.0'\ndependencies=['shared-lib']\n",
            encoding="utf-8",
        )

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {})

    assert ok, raw
    result = json.loads(raw)
    edge = next(edge for edge in result["dependencies"] if edge["from"] == "packages/app")
    assert edge["resolution"] == "candidate"
    assert not result["build_order_complete"]


def test_cargo_workspace_root_package_is_a_member():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "Cargo.toml").write_text(
            "[package]\nname='root-package'\nversion='0.1.0'\n"
            "[workspace]\nmembers=['crates/*']\n",
            encoding="utf-8",
        )
        crate = root / "crates" / "child"
        crate.mkdir(parents=True)
        (crate / "Cargo.toml").write_text(
            "[package]\nname='child'\nversion='0.1.0'\n", encoding="utf-8",
        )

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {})

    assert ok, raw
    result = json.loads(raw)
    assert {member["path"] for member in result["members"]} == {".", "crates/child"}


def test_cargo_root_without_members_includes_root_and_local_path_dependencies():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "Cargo.toml").write_text(
            "[package]\nname='root-app'\nversion='0.1.0'\n"
            "[workspace]\n"
            "[dependencies]\nlocal-lib={path='crates/local-lib'}\n",
            encoding="utf-8",
        )
        local = root / "crates" / "local-lib"
        unlisted = root / "crates" / "unlisted"
        local.mkdir(parents=True)
        unlisted.mkdir(parents=True)
        (local / "Cargo.toml").write_text(
            "[package]\nname='local-lib'\nversion='0.1.0'\n", encoding="utf-8",
        )
        (unlisted / "Cargo.toml").write_text(
            "[package]\nname='unlisted'\nversion='0.1.0'\n", encoding="utf-8",
        )

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {})

    assert ok, raw
    result = json.loads(raw)
    assert {member["path"] for member in result["members"]} == {".", "crates/local-lib"}
    assert {(edge["from"], edge["to"], edge["resolution"])
            for edge in result["dependencies"]} == {(".", "crates/local-lib", "confirmed")}


def test_workspace_graph_keeps_multiple_ecosystems_in_the_same_member_directory():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text(json.dumps({
            "private": True, "workspaces": ["packages/*"],
        }), encoding="utf-8")
        (root / "go.work").write_text(
            "go 1.24\nuse (\n ./packages/app\n ./packages/lib\n)\n", encoding="utf-8",
        )
        app = root / "packages" / "app"
        lib = root / "packages" / "lib"
        app.mkdir(parents=True)
        lib.mkdir(parents=True)
        (app / "package.json").write_text(json.dumps({
            "name": "node-app", "dependencies": {"node-lib": "workspace:*"},
        }), encoding="utf-8")
        (lib / "package.json").write_text(json.dumps({"name": "node-lib"}), encoding="utf-8")
        (app / "go.mod").write_text(
            "module example.com/app\n\ngo 1.24\nrequire example.com/lib v1.0.0\n", encoding="utf-8",
        )
        (lib / "go.mod").write_text("module example.com/lib\n\ngo 1.24\n", encoding="utf-8")

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {})

    assert ok, raw
    result = json.loads(raw)
    assert {(item["ecosystem"], item["path"]) for item in result["members"]} == {
        ("Go", "packages/app"), ("Go", "packages/lib"),
        ("Node.js", "packages/app"), ("Node.js", "packages/lib"),
    }
    assert {(edge["ecosystem"], edge["from"], edge["to"]) for edge in result["dependencies"]} == {
        ("Go", "packages/app", "packages/lib"),
        ("Node.js", "packages/app", "packages/lib"),
    }
    assert len(result["build_order_nodes"]) == 4
    assert len({(node["ecosystem"], node["workspace_root"], node["path"])
                for node in result["build_order_nodes"]}) == 4
    assert result["build_order_complete"]


def test_workspace_graph_reads_pnpm_patterns_exclusions_and_shared_config_candidates():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "pnpm-workspace.yaml").write_text(
            "packages:\n  - 'apps/*'\n  - 'packages/*'\n  - '!apps/ignored'\n",
            encoding="utf-8",
        )
        (root / "tsconfig.json").write_text("{}", encoding="utf-8")
        app = root / "apps" / "app"
        core = root / "packages" / "core"
        ignored = root / "apps" / "ignored"
        app.mkdir(parents=True)
        core.mkdir(parents=True)
        ignored.mkdir(parents=True)
        (app / "package.json").write_text(json.dumps({
            "name": "app", "dependencies": {"core": "workspace:*"},
        }), encoding="utf-8")
        (core / "package.json").write_text(json.dumps({"name": "core"}), encoding="utf-8")
        (ignored / "package.json").write_text(json.dumps({"name": "ignored"}), encoding="utf-8")

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {"member_limit": 1})

    assert ok, raw
    result = json.loads(raw)
    assert result["workspace_coverage_complete"]
    assert result["member_count_observed"] == 2
    assert {member["path"] for member in result["members"]} == {"apps/app"}
    root_info = result["workspace_roots"][0]
    assert any(item["path"] == "tsconfig.json" for item in root_info["shared_configuration_candidates"])
    assert result["members_truncated"]


def test_workspace_graph_reports_invalid_member_manifest_as_incomplete_scan():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text(
            json.dumps({"private": True, "workspaces": ["packages/*"]}), encoding="utf-8",
        )
        member = root / "packages" / "broken"
        member.mkdir(parents=True)
        (member / "package.json").write_text("{invalid", encoding="utf-8")

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {})

    assert ok, raw
    result = json.loads(raw)
    assert not result["scan_complete"]
    assert not result["workspace_coverage_complete"]
    assert result["error_count"] > 0


def test_go_workspace_with_missing_use_module_reports_incomplete_coverage():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "go.work").write_text("go 1.24\nuse ./missing\n", encoding="utf-8")

        ok, raw = run_tool(Workspace(temp), "workspace_graph", {})

    assert ok, raw
    result = json.loads(raw)
    assert not result["scan_complete"]
    assert not result["workspace_coverage_complete"]
    assert any(error["error"] == "go_workspace_member_module_not_found"
               for error in result["errors"])


def test_project_inventory_reports_direct_go_and_cargo_dependencies():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "go.mod").write_text(
            "module example.com/acme/app\n"
            "go 1.23\n"
            "require\t(\n"
            "    github.com/pkg/errors v0.9.1\n"
            "    github.com/google/uuid v1.6.0 // indirect\n"
            ")\n"
            "replace github.com/pkg/errors => ../local-errors\n",
            encoding="utf-8",
        )
        (root / "Cargo.toml").write_text(
            "[package]\nname = 'sample-app'\nversion = '0.1.0'\n\n"
            "[dependencies]\nserde = { version = '1.0', features = ['derive'] }\n"
            "local_lib = { path = '../local-lib' }\n"
            "renamed = { package = 'actual-crate', version = '2.0' }\n\n"
            "[dev-dependencies]\nmockito = '1'\n\n"
            "[target.'cfg(windows)'.dependencies]\nwindows = '0.62'\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    result = json.loads(raw)
    dependencies = result["dependency_evidence"]
    go_rows = {row["name"]: row for row in dependencies if row["ecosystem"] == "Go"}
    cargo_rows = {row["name"]: row for row in dependencies if row["ecosystem"] == "Rust"}
    assert go_rows["github.com/pkg/errors"]["source_kind"] == "local_path"
    assert go_rows["github.com/google/uuid"]["marker"] == "indirect"
    assert cargo_rows["serde"]["requirement"] == "1.0"
    assert cargo_rows["local_lib"]["source_kind"] == "local_path"
    assert cargo_rows["renamed"]["package_name"] == "actual-crate"
    assert cargo_rows["windows"]["marker"] == "cfg(windows)"
    assert result["dependency_coverage_complete"]
    assert result["dependency_error_count"] == 0


def test_call_graph_resolves_cross_module_python_calls_with_source_evidence():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        package = root / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "main.py").write_text(
            "from .helper import target as aliased_target\n\n"
            "def run():\n"
            "    return aliased_target(2)\n",
            encoding="utf-8",
        )
        (package / "helper.py").write_text(
            "def target(value):\n"
            "    return value\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "call_graph", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["provider"] == "Pyan3"
    assert result["provider_version"] == "2.9.0"
    assert result["scan_complete"] is True
    caller = next(node for node in result["nodes"] if node["qualified_name"] == "pkg.main.run")
    callee = next(node for node in result["nodes"] if node["qualified_name"] == "pkg.helper.target")
    assert caller["path"] == "pkg/main.py"
    assert caller["definition_line"] == 3
    assert callee["path"] == "pkg/helper.py"
    edge = next(
        edge for edge in result["edges"]
        if edge["caller_id"] == caller["id"] and edge["callee_id"] == callee["id"]
    )
    assert edge["provider_relation"] == "uses"
    assert edge["relation"] == "call_candidate"
    assert edge["call_sites"] == [{
        "path": "pkg/main.py", "line": 4, "expression": "aliased_target",
    }]
    assert edge["evidence"][0]["path"] == "pkg/main.py"
    assert edge["evidence"][1]["path"] == "pkg/helper.py"


def test_call_graph_does_not_assign_same_name_import_alias_to_wrong_module():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "a.py").write_text("def target():\n    return 'a'\n", encoding="utf-8")
        (root / "b.py").write_text("def target():\n    return 'b'\n", encoding="utf-8")
        (root / "main.py").write_text(
            "from a import target as from_a\nfrom b import target as from_b\n"
            "def run():\n    return from_b()\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "call_graph", {})

    assert ok, raw
    result = json.loads(raw)
    caller = next(node for node in result["nodes"] if node["qualified_name"] == "main.run")
    a_target = next(node for node in result["nodes"] if node["qualified_name"] == "a.target")
    b_target = next(node for node in result["nodes"] if node["qualified_name"] == "b.target")
    a_edge = next((edge for edge in result["edges"]
                   if edge["caller_id"] == caller["id"] and edge["callee_id"] == a_target["id"]), None)
    b_edge = next(edge for edge in result["edges"]
                  if edge["caller_id"] == caller["id"] and edge["callee_id"] == b_target["id"])
    assert a_edge is None or a_edge["call_sites"] == []
    assert b_edge["call_sites"] == [{
        "path": "main.py", "line": 4, "expression": "from_b",
    }]


def test_call_graph_preserves_unresolved_call_candidates_instead_of_dropping_them():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "app.py").write_text(
            "def run(value):\n    return custom_dispatch(value)\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "call_graph", {})

    assert ok, raw
    result = json.loads(raw)
    caller = next(node for node in result["nodes"] if node["qualified_name"] == "app.run")
    target = next(node for node in result["nodes"]
                  if node["qualified_name"] == "custom_dispatch")
    edge = next(edge for edge in result["edges"]
                if edge["caller_id"] == caller["id"] and edge["callee_id"] == target["id"])
    assert target["target_kind"] == "unresolved_call_target"
    assert edge["relation"] == "unresolved_call_candidate"
    assert edge["call_sites"] == [{
        "path": "app.py", "line": 2, "expression": "custom_dispatch",
    }]


def test_call_graph_pages_nodes_and_edges_against_content_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "a.py").write_text(
            "def first():\n    second()\ndef second():\n    third()\ndef third():\n    return 3\n",
            encoding="utf-8",
        )
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "call_graph", {"node_limit": 2, "edge_limit": 1})
        assert ok, raw
        first = json.loads(raw)
        assert first["nodes_more"] is True
        assert first["edges_more"] is True

        ok, raw = run_tool(workspace, "call_graph", {
            "node_offset": first["next_node_offset"],
            "edge_offset": first["next_edge_offset"],
            "node_limit": 10,
            "edge_limit": 10,
            "snapshot": first["snapshot"],
        })

    assert ok, raw
    second = json.loads(raw)
    assert second["snapshot"] == first["snapshot"]
    assert second["nodes_more"] is False
    assert second["edges_more"] is False
    assert not ({node["id"] for node in first["nodes"]}
                & {node["id"] for node in second["nodes"]})
    assert not ({edge["id"] for edge in first["edges"]}
                & {edge["id"] for edge in second["edges"]})


def test_call_graph_rejects_stale_page_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "main.py"
        source.write_text("def first():\n    second()\ndef second():\n    return 1\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "call_graph", {"node_limit": 1})
        assert ok, raw
        first = json.loads(raw)
        assert first["nodes_more"]
        source.write_text("def first():\n    third()\ndef third():\n    return 2\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "call_graph", {
            "node_offset": first["next_node_offset"], "snapshot": first["snapshot"],
        })

    assert not ok
    assert "snapshot_changed" in raw


def test_call_graph_reuses_unchanged_python_parse_across_requests():
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "main.py"
        source.write_text("def run():\n    return 1\n", encoding="utf-8")
        original_parse = project_intelligence.ast.parse
        parsed_files = []

        def counting_parse(text, filename="<unknown>", *args, **kwargs):
            if filename == "main.py":
                parsed_files.append(filename)
            return original_parse(text, filename=filename, *args, **kwargs)

        results = []
        with patch.object(project_intelligence.ast, "parse", side_effect=counting_parse):
            for _ in range(2):
                ok, raw = run_tool(Workspace(temp), "call_graph", {})
                assert ok, raw
                results.append(json.loads(raw))

    assert parsed_files == ["main.py"]
    assert results[0]["parse_cache_misses"] == 1
    assert results[0]["parse_cache_hits"] == 0
    assert results[1]["parse_cache_hits"] == 1
    assert results[1]["parse_cache_misses"] == 0


def test_call_graph_parse_cache_invalidates_same_size_content_with_restored_mtime():
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "main.py"
        source.write_text("def first():\n    return 1\n", encoding="utf-8")
        original_stat = source.stat()
        original_parse = project_intelligence.ast.parse
        parsed_files = []

        def counting_parse(text, filename="<unknown>", *args, **kwargs):
            if filename == "main.py":
                parsed_files.append(filename)
            return original_parse(text, filename=filename, *args, **kwargs)

        workspace = Workspace(temp)
        with patch.object(project_intelligence.ast, "parse", side_effect=counting_parse):
            ok, raw = run_tool(workspace, "call_graph", {})
            assert ok, raw
            first = json.loads(raw)

            source.write_text("def third():\n    return 3\n", encoding="utf-8")
            os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
            ok, raw = run_tool(workspace, "call_graph", {})
            assert ok, raw
            changed = json.loads(raw)

    assert parsed_files == ["main.py", "main.py"]
    assert changed["snapshot"] != first["snapshot"]
    assert first["parse_cache_misses"] == changed["parse_cache_misses"] == 1
    assert changed["parse_cache_hits"] == 0
    assert any(node["qualified_name"] == "main.third" for node in changed["nodes"])


def test_call_graph_parse_cache_uses_bounded_lru_eviction():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        for name in ("a.py", "b.py", "c.py"):
            (root / name).write_text("def run():\n    return 1\n", encoding="utf-8")
        original_parse = project_intelligence.ast.parse
        parsed_files = []

        def counting_parse(text, filename="<unknown>", *args, **kwargs):
            if filename in {"a.py", "b.py", "c.py"}:
                parsed_files.append(filename)
            return original_parse(text, filename=filename, *args, **kwargs)

        with patch.object(project_intelligence, "_CALL_GRAPH_PARSE_CACHE_MAX_ENTRIES", 2,
                          create=True):
            with patch.object(project_intelligence.ast, "parse", side_effect=counting_parse):
                for name in ("a.py", "b.py", "a.py", "c.py", "b.py"):
                    ok, raw = run_tool(Workspace(temp), "call_graph", {"path": name})
                    assert ok, raw

    assert parsed_files == ["a.py", "b.py", "c.py", "b.py"]


def test_call_graph_parse_cache_rebuilds_import_aliases_after_content_change():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "a.py").write_text("def target():\n    return 1\n", encoding="utf-8")
        source = root / "b.py"
        source.write_text(
            "from a import target as old_name\n\n"
            "def run():\n    return old_name()\n",
            encoding="utf-8",
        )
        original_stat = source.stat()
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "call_graph", {})
        assert ok, raw
        first = json.loads(raw)

        source.write_text(
            "from a import target as new_name\n\n"
            "def run():\n    return new_name()\n",
            encoding="utf-8",
        )
        os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        ok, raw = run_tool(workspace, "call_graph", {})

    assert ok, raw
    changed = json.loads(raw)
    caller = next(node for node in changed["nodes"] if node["qualified_name"] == "b.run")
    target = next(node for node in changed["nodes"] if node["qualified_name"] == "a.target")
    edge = next(edge for edge in changed["edges"]
                if edge["caller_id"] == caller["id"] and edge["callee_id"] == target["id"])
    assert edge["call_sites"] == [{
        "path": "b.py", "line": 4, "expression": "new_name",
    }]
    assert changed["snapshot"] != first["snapshot"]


def test_duplicate_code_scan_skips_unneeded_import_alias_walk():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "a.py").write_text("def target():\n    return 1\n", encoding="utf-8")
        (root / "app.py").write_text(
            "from a import target as aliased_target\n\n"
            "def first(value):\n"
            "    adjusted = value + 1\n"
            "    doubled = adjusted * 2\n"
            "    return doubled\n\n"
            "def second(value):\n"
            "    adjusted = value + 1\n"
            "    doubled = adjusted * 2\n"
            "    return doubled\n\n"
            "def use():\n"
            "    return aliased_target()\n",
            encoding="utf-8",
        )
        cache_put = project_intelligence._call_graph_parse_cache_put
        with patch.object(project_intelligence, "_call_graph_parse_cache_put",
                          wraps=cache_put) as cache_put_spy:
            workspace = Workspace(temp)
            ok, raw = run_tool(workspace, "duplicate_code", {})
            assert ok, raw
            first = json.loads(raw)
            ok, raw = run_tool(workspace, "duplicate_code", {})
            assert ok, raw
            second = json.loads(raw)
            ok, raw = run_tool(workspace, "call_graph", {})

    assert ok, raw
    graph = json.loads(raw)
    assert first["duplicates_total"] > 0
    assert first["parse_cache_misses"] == 2
    assert first["parse_cache_hits"] == 0
    assert second["parse_cache_hits"] == 2
    assert second["parse_cache_misses"] == 0
    assert cache_put_spy.call_count == 2
    assert all(call.args[3] is None for call in cache_put_spy.call_args_list)
    assert graph["parse_cache_hits"] == 2
    caller = next(node for node in graph["nodes"] if node["qualified_name"] == "app.use")
    target = next(node for node in graph["nodes"] if node["qualified_name"] == "a.target")
    edge = next(edge for edge in graph["edges"]
                if edge["caller_id"] == caller["id"] and edge["callee_id"] == target["id"])
    assert edge["call_sites"] == [{
        "path": "app.py", "line": 14, "expression": "aliased_target",
    }]


def test_call_graph_marks_parse_errors_and_oversized_files_incomplete():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "valid.py").write_text("def present():\n    return 1\n", encoding="utf-8")
        (root / "broken.py").write_text("def broken(:\n", encoding="utf-8")
        (root / "large.py").write_text("x = 0\n" * 400_000, encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "call_graph", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["scan_complete"] is False
    assert result["files_skipped_parse"] == 1
    assert result["files_skipped_oversize"] == 1
    assert result["coverage_warnings"]
    assert any(node["qualified_name"].endswith(".present") for node in result["nodes"])


def test_call_graph_excludes_generated_and_test_trees_by_default_but_can_include_tests():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        tests = root / "tests"
        tests.mkdir()
        (root / "app.py").write_text("def live():\n    return 1\n", encoding="utf-8")
        (tests / "test_app.py").write_text("def test_case():\n    return 1\n", encoding="utf-8")
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "call_graph", {})
        assert ok, raw
        default = json.loads(raw)
        assert "tests" in default["excluded_directories"]
        assert not any(node["path"] == "tests/test_app.py" for node in default["nodes"])

        ok, raw = run_tool(workspace, "call_graph", {"include_tests": True})

    assert ok, raw
    included = json.loads(raw)
    assert any(node["path"] == "tests/test_app.py" for node in included["nodes"])


def test_call_graph_never_executes_analyzed_source():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        marker = root / "executed.txt"
        (root / "app.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('bad')\n"
            "def run():\n    return 1\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "call_graph", {})

    assert ok, raw
    assert not marker.exists()
    assert json.loads(raw)["analysis_mode"] == "static_no_execution"


def test_call_graph_is_registered_read_only_and_selected_for_call_graph_requests():
    from analysis_policy import READONLY_ANALYSIS_TOOLS
    from tools import READONLY_PARALLEL_TOOLS, TOOL_REGISTRY

    registry = TOOL_REGISTRY.get("call_graph")
    assert registry is not None
    assert "read_only" in registry.capabilities
    assert "call_graph" in READONLY_ANALYSIS_TOOLS
    assert "call_graph" in READONLY_PARALLEL_TOOLS
    offered = {
        item["function"]["name"]
        for item in Agent(None, None, "test")._tools_for_task("Erstelle einen Python call graph")
    }
    assert "call_graph" in offered


def test_dead_code_reports_candidates_without_mislabeling_exports_or_dynamic_handlers():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "app.py").write_text(
            "__all__ = ['_published']\n"
            "def _unused():\n    return 1\n\n"
            "def _used():\n    return 2\n\n"
            "def run():\n    return _used()\n\n"
            "def _published():\n    return 3\n\n"
            "def _reflected():\n    return 4\n\n"
            "globals().get('_reflected')\n\n"
            "@framework.route('/health')\n"
            "def _handler():\n    return 'ok'\n",
            encoding="utf-8",
        )
        marker = root / "executed.txt"
        (root / "side_effect.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('bad')\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "dead_code", {})

    assert ok, raw
    result = json.loads(raw)
    by_name = {item["name"]: item for item in result["symbols"]}
    assert by_name["_unused"]["status"] == "unreferenced_candidate"
    assert by_name["_used"]["status"] == "referenced"
    assert by_name["_published"]["status"] == "external_api_risk"
    assert by_name["_reflected"]["status"] == "dynamic_usage_risk"
    assert by_name["_handler"]["status"] == "registration_risk"
    assert result["coverage_complete"] is False
    assert result["analysis_mode"] == "static_no_execution"
    assert not marker.exists()


def test_dead_code_paginates_by_snapshot_and_is_selected_as_read_only_analysis():
    from analysis_policy import READONLY_ANALYSIS_TOOLS
    from tools import READONLY_PARALLEL_TOOLS, TOOL_REGISTRY

    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "app.py"
        source.write_text(
            "def _first():\n    return 1\n\ndef _second():\n    return 2\n",
            encoding="utf-8",
        )
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "dead_code", {"limit": 1})
        assert ok, raw
        first = json.loads(raw)
        assert first["more"] is True
        ok, raw = run_tool(workspace, "dead_code", {
            "offset": first["next_offset"], "limit": 1,
            "snapshot": first["snapshot"],
        })
        assert ok, raw
        second = json.loads(raw)
        assert second["snapshot"] == first["snapshot"]
        assert second["more"] is False
        assert first["symbols"][0]["id"] != second["symbols"][0]["id"]

        source.write_text("def _changed():\n    return 3\n", encoding="utf-8")
        ok, raw = run_tool(workspace, "dead_code", {
            "offset": 1, "snapshot": first["snapshot"],
        })

    assert not ok
    assert "snapshot_changed" in raw
    assert TOOL_REGISTRY.get("dead_code") is not None
    assert "dead_code" in READONLY_ANALYSIS_TOOLS
    assert "dead_code" in READONLY_PARALLEL_TOOLS
    offered = {
        item["function"]["name"]
        for item in Agent(None, None, "test")._tools_for_task("Finde ungenutzte Funktionen")
    }
    assert "dead_code" in offered


def test_duplicate_code_finds_repeated_python_blocks_without_executing_source():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        marker = root / "executed.txt"
        (root / "app.py").write_text(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('bad')\n\n"
            "def first(source):\n"
            "    value = source.strip()\n"
            "    if not value:\n"
            "        return 'empty'\n"
            "    return value.lower()\n\n"
            "def second(source):\n"
            "    value = source.strip()\n"
            "    if not value:\n"
            "        return 'empty'\n"
            "    return value.lower()\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "duplicate_code", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["analysis_mode"] == "static_no_execution"
    assert result["coverage_complete"] is False
    duplicate = next(item for item in result["duplicates"]
                     if item["occurrence_count"] == 2)
    assert duplicate["comparison"] == "exact_ast"
    assert {item["start_line"] for item in duplicate["occurrences"]} == {5, 11}
    assert not marker.exists()


def test_duplicate_code_pages_snapshot_and_is_selected_read_only():
    from analysis_policy import READONLY_ANALYSIS_TOOLS
    from tools import READONLY_PARALLEL_TOOLS, TOOL_REGISTRY

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "a.py").write_text(
            "def one(x):\n    a = x.strip()\n    b = a.lower()\n    return b\n"
            "def two(x):\n    a = x.strip()\n    b = a.lower()\n    return b\n",
            encoding="utf-8",
        )
        (root / "b.py").write_text(
            "def three(values):\n    items = list(values)\n    if not items:\n        return []\n    return items[:2]\n"
            "def four(values):\n    items = list(values)\n    if not items:\n        return []\n    return items[:2]\n",
            encoding="utf-8",
        )
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "duplicate_code", {"limit": 1})
        assert ok, raw
        first = json.loads(raw)
        assert first["more"] is True
        ok, raw = run_tool(workspace, "duplicate_code", {
            "offset": first["next_offset"], "limit": 1,
            "snapshot": first["snapshot"],
        })
        assert ok, raw
        second = json.loads(raw)
        assert second["snapshot"] == first["snapshot"]
        assert second["more"] is False
        (root / "b.py").write_text("def changed():\n    return 0\n", encoding="utf-8")
        ok, raw = run_tool(workspace, "duplicate_code", {
            "offset": 1, "snapshot": first["snapshot"],
        })

    assert not ok
    assert "snapshot_changed" in raw
    assert TOOL_REGISTRY.get("duplicate_code") is not None
    assert "duplicate_code" in READONLY_ANALYSIS_TOOLS
    assert "duplicate_code" in READONLY_PARALLEL_TOOLS
    offered = {
        item["function"]["name"]
        for item in Agent(None, None, "test")._tools_for_task("Finde doppelte Codeblöcke")
    }
    assert "duplicate_code" in offered


def test_complexity_analyzes_supported_languages_without_executing_source():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        marker = root / "executed.txt"
        (root / "module.py").write_text(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('bad')\n\n"
            "def choose(value, fallback):\n"
            "    if value and fallback:\n"
            "        return value\n"
            "    elif value:\n"
            "        return fallback\n"
            "    return None\n",
            encoding="utf-8",
        )
        (root / "module.js").write_text(
            "export function select(value) {\n"
            "  if (value) return value;\n"
            "  return null;\n"
            "}\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "complexity", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["analysis_mode"] == "static_no_execution"
    assert result["provider"] == "Lizard"
    assert {item["path"] for item in result["functions"]} == {
        "module.py", "module.js",
    }
    by_name = {item["name"]: item for item in result["functions"]}
    python_function = by_name["choose"]
    assert python_function["cyclomatic_complexity"] >= 3
    assert python_function["parameter_count"] == 2
    assert python_function["nloc"] >= 5
    assert python_function["complexity_rank"] in {"A", "B", "C", "D", "E", "F"}
    assert python_function["interpretation"]
    assert not marker.exists()


def test_complexity_pages_results_and_rejects_stale_snapshots():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "a.py").write_text(
            "def alpha(value):\n    return value\n\n"
            "def beta(value):\n    return not value\n",
            encoding="utf-8",
        )
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "complexity", {"limit": 1})
        assert ok, raw
        first = json.loads(raw)
        assert first["more"] is True
        ok, raw = run_tool(workspace, "complexity", {
            "offset": first["next_offset"], "limit": 1,
            "snapshot": first["snapshot"],
        })
        assert ok, raw
        second = json.loads(raw)
        assert second["snapshot"] == first["snapshot"]
        assert second["more"] is False
        (root / "a.py").write_text("def changed():\n    return 3\n", encoding="utf-8")
        ok, raw = run_tool(workspace, "complexity", {
            "offset": 1, "snapshot": first["snapshot"],
        })

    assert not ok
    assert "snapshot_changed" in raw


def test_complexity_is_registered_read_only_and_selected_by_agent():
    from analysis_policy import READONLY_ANALYSIS_TOOLS
    from tools import READONLY_PARALLEL_TOOLS, TOOL_REGISTRY

    assert TOOL_REGISTRY.get("complexity") is not None
    assert "complexity" in READONLY_ANALYSIS_TOOLS
    assert "complexity" in READONLY_PARALLEL_TOOLS
    offered = {
        item["function"]["name"]
        for item in Agent(None, None, "test")._tools_for_task(
            "Berechne und interpretiere die Komplexität jeder Funktion"
        )
    }
    assert "complexity" in offered


def test_complexity_uses_bounded_parser_cache_across_pages():
    import complexity_analysis
    import lizard

    with complexity_analysis._ANALYSIS_CACHE_LOCK:
        complexity_analysis._ANALYSIS_CACHE.clear()
        complexity_analysis._ANALYSIS_CACHE_BYTES = 0
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "cache_probe.py").write_text(
            "def cache_probe_first(value):\n    return value\n\n"
            "def cache_probe_second(value):\n    return not value\n",
            encoding="utf-8",
        )
        workspace = Workspace(temp)
        original = lizard.analyze_file.analyze_source_code
        with patch.object(lizard.analyze_file, "analyze_source_code", wraps=original) as analyze:
            ok, raw = run_tool(workspace, "complexity", {"limit": 1})
            assert ok, raw
            first = json.loads(raw)
            ok, raw = run_tool(workspace, "complexity", {
                "offset": first["next_offset"], "limit": 1,
                "snapshot": first["snapshot"],
            })

    assert ok, raw
    assert analyze.call_count == 1


def test_complexity_rank_reports_the_documented_ccn_bands():
    from complexity_analysis import _complexity_rank

    assert [_complexity_rank(value)[0] for value in (1, 5, 6, 10, 11, 20, 21, 30, 31, 40, 41)] == [
        "A", "A", "B", "B", "C", "C", "D", "D", "E", "E", "F",
    ]


def test_complexity_marks_file_limit_as_incomplete_coverage():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "a.py").write_text("def first():\n    return 1\n", encoding="utf-8")
        (root / "b.js").write_text("function second() { return 2; }\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "complexity", {"file_limit": 1})

    assert ok, raw
    result = json.loads(raw)
    assert result["discovery_truncated"] is True
    assert result["scan_complete"] is False
    assert result["coverage_complete"] is False
    assert result["files_scanned"] == 1


def test_project_inventory_resolves_cargo_workspace_inheritance_without_duplication():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        member = root / "crates" / "app"
        member.mkdir(parents=True)
        (root / "Cargo.toml").write_text(
            "[workspace]\nmembers = ['crates/app']\n\n"
            "[workspace.dependencies]\nserde = { version = '1.0', features = ['derive'] }\n",
            encoding="utf-8",
        )
        (member / "Cargo.toml").write_text(
            "[package]\nname = 'app'\nversion = '0.1.0'\n\n"
            "[dependencies]\nserde = { workspace = true }\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    result = json.loads(raw)
    serde_rows = [
        row for row in result["dependency_evidence"]
        if row["ecosystem"] == "Rust" and row["name"] == "serde"
    ]
    assert len(serde_rows) == 2
    assert {row["relationship"] for row in serde_rows} == {
        "workspace_declares", "inherits_workspace_declaration",
    }
    inherited = next(row for row in serde_rows if row["relationship"] == "inherits_workspace_declaration")
    assert inherited["requirement"] == "1.0"
    assert inherited["extras"] == ["derive"]


def test_inventory_dependency_pages_reject_changed_manifest_content_with_same_mtime():
    import os

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        manifest = root / "package.json"
        manifest.write_text(
            '{"name":"root","dependencies":{"a":"1","b":"1"}}',
            encoding="utf-8",
        )
        original_stat = manifest.stat()
        ok, raw = run_tool(Workspace(temp), "project_inventory", {
            "dependency_limit": 1,
        })
        assert ok, raw
        first = json.loads(raw)
        assert first["dependency_snapshot_complete"]
        assert first["dependency_snapshot_files_hashed"] == 1
        manifest.write_text(
            '{"name":"root","dependencies":{"a":"2","b":"2"}}',
            encoding="utf-8",
        )
        os.utime(manifest, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        next_ok, next_raw = run_tool(Workspace(temp), "project_inventory", {
            "dependency_offset": 1,
            "dependency_limit": 1,
            "snapshot": first["inventory_snapshot"],
        })

    assert not next_ok
    assert "geändert" in next_raw


def test_dependency_pagination_stops_when_manifest_cannot_be_snapshotted():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text(
            '{"name":"root","dependencies":{"a":"1","b":"1"}}',
            encoding="utf-8",
        )
        nested = root / "packages" / "large"
        nested.mkdir(parents=True)
        (nested / "package.json").write_bytes(b" " * 1_000_001)
        ok, raw = run_tool(Workspace(temp), "project_inventory", {"dependency_limit": 1})
        assert ok, raw
        first = json.loads(raw)
        assert not first["dependency_snapshot_complete"]
        assert first["dependency_snapshot_issue_count"] == 1
        next_ok, next_raw = run_tool(Workspace(temp), "project_inventory", {
            "dependency_offset": 1,
            "dependency_limit": 1,
            "snapshot": first["inventory_snapshot"],
        })

    assert not next_ok
    assert "nicht sicher fortgesetzt" in next_raw


def test_architecture_mapping_groups_components_and_resolves_local_imports():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "backend" / "services").mkdir(parents=True)
        (root / "frontend" / "ui").mkdir(parents=True)
        (root / "backend" / "__init__.py").write_text("", encoding="utf-8")
        (root / "backend" / "services" / "__init__.py").write_text("", encoding="utf-8")
        (root / "backend" / "app.py").write_text("from .services import api\n", encoding="utf-8")
        (root / "backend" / "services" / "api.py").write_text("def handle():\n    return None\n", encoding="utf-8")
        (root / "frontend" / "ui" / "main.ts").write_text('import { start } from "./start";\n', encoding="utf-8")
        (root / "frontend" / "ui" / "start.ts").write_text("export function start() {}\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["scan_complete"]
    assert {component["id"] for component in result["components"]} == {"backend", "frontend"}
    assert next(item for item in result["components"] if item["id"] == "frontend")["layer"] == "presentation"
    assert {edge["from"] for edge in result["local_import_edges"]} == {"backend/app", "frontend/ui/main"}
    assert {"backend/services/api", "frontend/ui/start"} <= {edge["to"] for edge in result["local_import_edges"]}
    assert "not runtime communication" in result["evidence_basis"]


def test_architecture_mapping_resolves_aliased_python_symbol_imports():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "pkg").mkdir()
        (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (root / "pkg" / "consumer.py").write_text(
            "from .service import run as start\nstart()\n", encoding="utf-8",
        )
        (root / "pkg" / "service.py").write_text(
            "def run():\n    return 'ok'\n", encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["symbol_relationships_complete"] is True
    assert result["symbol_relationship_count"] == 1
    edge = result["symbol_relationships"][0]
    assert edge == {
        "from": "pkg/consumer",
        "to": "pkg/service",
        "symbol": "run",
        "binding": "start",
        "import_line": 1,
        "definition_line": 1,
        "definition_kind": "function",
        "resolution": "unique_top_level_python_definition_candidate",
    }


def test_architecture_mapping_resolves_imports_relative_to_selected_subdirectory():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        backend = root / "backend"
        backend.mkdir()
        (backend / "consumer.py").write_text(
            "from service import run\n", encoding="utf-8",
        )
        (backend / "service.py").write_text(
            "def run(): pass\n", encoding="utf-8",
        )
        ok, raw = run_tool(
            Workspace(temp), "architecture_mapping", {"path": "backend"},
        )

    assert ok, raw
    result = json.loads(raw)
    assert {edge["to"] for edge in result["local_import_edges"]} == {"service"}
    assert result["symbol_relationships"][0]["from"] == "consumer"
    assert result["symbol_relationships"][0]["to"] == "service"


def test_architecture_mapping_distinguishes_ambiguous_and_nonlocal_symbol_imports():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "pkg").mkdir()
        (root / "pkg" / "consumer.py").write_text(
            "from .service import run\nimport requests\n", encoding="utf-8",
        )
        (root / "pkg" / "service.py").write_text(
            "def run(): pass\ndef run(): pass\n", encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["ambiguous_symbol_imports"] == 1
    assert result["unresolved_local_symbol_imports"] == 0
    assert result["symbol_relationships"] == []
    assert result["symbol_import_issues"][0] == {
        "from": "pkg/consumer",
        "import_line": 1,
        "module": ".service",
        "symbol": "run",
        "binding": "run",
        "status": "multiple_top_level_definitions",
    }


def test_architecture_mapping_does_not_treat_attribute_assignment_as_module_definition():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "pkg").mkdir()
        (root / "pkg" / "consumer.py").write_text(
            "from .service import holder\n", encoding="utf-8",
        )
        (root / "pkg" / "service.py").write_text(
            "holder.value = 1\n", encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["symbol_relationships"] == []
    assert result["unresolved_local_symbol_imports"] == 1


def test_architecture_mapping_marks_non_python_symbol_coverage_incomplete():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "consumer.py").write_text("from local import run\n", encoding="utf-8")
        (root / "local.py").write_text("def run(): pass\n", encoding="utf-8")
        (root / "index.ts").write_text(
            'import { start } from "./start";\n', encoding="utf-8",
        )
        (root / "start.ts").write_text("export function start() {}\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["scan_complete"] is True
    assert result["symbol_relationships_complete"] is False
    assert result["symbol_relationships_unsupported_languages"] == ["javascript/typescript"]


def test_architecture_mapping_reports_unresolved_local_symbol_and_star_imports():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "pkg").mkdir()
        (root / "pkg" / "consumer.py").write_text(
            "from .service import absent\nfrom .service import *\n", encoding="utf-8",
        )
        (root / "pkg" / "service.py").write_text("def present(): pass\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    issues = {(row["symbol"], row["status"], row["import_line"]) for row in result["symbol_import_issues"]}
    assert issues == {
        ("absent", "no_unique_top_level_definition", 1),
        ("*", "star_import_not_resolved", 2),
    }
    assert result["symbol_import_issues_observed"] == 2
    assert result["symbol_relationships_complete"] is False


def test_architecture_mapping_reports_truncation_and_invalid_bounds():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "a.py").write_text("import b\n", encoding="utf-8")
        (Path(temp) / "b.py").write_text("import a\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {"edge_limit": 1})
        assert ok, raw
        result = json.loads(raw)
        assert result["edge_count_observed"] == 2
        assert result["edges_truncated"]
        assert result["scan_complete"]
        ok, error = run_tool(Workspace(temp), "architecture_mapping", {"file_limit": 0})
        assert not ok
        assert "file_limit" in error


def test_architecture_mapping_resolves_from_dot_import_sibling_inside_package():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "pkg").mkdir()
        (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (root / "pkg" / "consumer.py").write_text(
            "from . import sibling\n", encoding="utf-8",
        )
        (root / "pkg" / "sibling.py").write_text("VALUE = 1\n", encoding="utf-8")
        (root / "sibling.py").write_text("VALUE = 2\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    targets = {
        edge["to"] for edge in result["local_import_edges"]
        if edge["from"] == "pkg/consumer"
    }
    assert "pkg/sibling" in targets
    assert "sibling" not in targets
    target_edge = next(
        edge for edge in result["local_import_edges"]
        if edge["from"] == "pkg/consumer" and edge["to"] == "pkg/sibling"
    )
    assert "line 1" in target_edge["evidence"]


def test_architecture_mapping_marks_parse_errors_as_incomplete_coverage():
    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "broken.py").write_text("def broken(:\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["parse_or_read_errors"] == 1
    assert result["scan_complete"] is False


def test_architecture_mapping_marks_oversized_source_as_incomplete_coverage():
    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "large.py").write_bytes(b"VALUE = 1\n" + b"#" * (4 * 1024 * 1024))
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["parse_or_read_errors"] == 1
    assert result["scan_complete"] is False


def test_architecture_mapping_distinguishes_unanalyzed_target_from_missing_symbol():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "pkg").mkdir()
        (root / "pkg" / "consumer.py").write_text(
            "from .service import run\n", encoding="utf-8",
        )
        (root / "pkg" / "service.py").write_bytes(
            b"def run(): pass\n" + b"#" * (4 * 1024 * 1024),
        )
        ok, raw = run_tool(Workspace(temp), "architecture_mapping", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["unresolved_local_symbol_imports"] == 0
    assert result["unanalyzed_local_symbol_imports"] == 1
    assert result["symbol_import_issues"][0]["status"] == "target_module_not_analyzed"


def test_database_schema_inventory_reads_sql_migrations_and_paginates():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "migrations").mkdir()
        (root / "migrations" / "001.sql").write_text(
            "-- initial schema\n"
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name VARCHAR(80));\n"
            "CREATE TABLE notes (id INTEGER PRIMARY KEY, user_id INTEGER, "
            "CONSTRAINT fk_user FOREIGN KEY (user_id) REFERENCES users (id), "
            "owner_id INTEGER REFERENCES users(id), summary TEXT DEFAULT '-- keep');\n"
            "ALTER TABLE notes ADD CONSTRAINT fk_owner FOREIGN KEY (owner_id) REFERENCES users(id);\n",
            encoding="utf-8",
        )
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "database_schema_inventory", {"limit": 2})
        assert ok, raw
        first = json.loads(raw)
        assert first["more"]
        assert first["returned"] == 2
        ok, raw = run_tool(workspace, "database_schema_inventory", {
            "offset": first["next_offset"], "limit": 10,
            "snapshot": first["database_schema_snapshot"],
        })
        assert ok, raw
        second = json.loads(raw)
        all_items = first["items"] + second["items"]
        assert {item["table"] for item in all_items if item["kind"] == "table"} == {"users", "notes"}
        notes = next(item for item in all_items if item["kind"] == "table" and item["table"] == "notes")
        assert {column["name"] for column in json.loads(notes["columns"])} >= {"id", "user_id", "owner_id", "summary"}
        assert {item["references_table"] for item in all_items if item["kind"] == "foreign_key"} == {"users"}
        assert not second["more"]


def test_database_schema_inventory_reads_sqlite_read_only_and_rejects_stale_cursor():
    import sqlite3
    with tempfile.TemporaryDirectory() as temp:
        db_path = Path(temp) / "app.sqlite"
        connection = sqlite3.connect(db_path)
        connection.executescript(
            "CREATE TABLE parent (id INTEGER PRIMARY KEY);"
            "CREATE TABLE child (parent_id INTEGER REFERENCES parent(id));"
        )
        connection.close()
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "database_schema_inventory", {"limit": 1})
        assert ok, raw
        result = json.loads(raw)
        assert result["more"]
        assert result["items"][0]["basis"] == "SQLite PRAGMA foreign_key_list" or result["items"][0]["basis"] == "SQLite sqlite_schema"
        assert db_path.exists()
        (Path(temp) / "change.sql").write_text("CREATE TABLE extra (id INTEGER);", encoding="utf-8")
        ok, error = run_tool(workspace, "database_schema_inventory", {
            "offset": result["next_offset"], "snapshot": result["database_schema_snapshot"],
        })
        assert not ok
        assert "geändert" in error


def test_api_endpoint_inventory_finds_python_django_and_express_routes():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "api.py").write_text(
            "from fastapi import FastAPI\napp = FastAPI()\n"
            "@app.get('/users/{user_id}')\ndef get_user(user_id: int): return user_id\n"
            "@app.api_route('/sync', methods=['POST', 'PUT'])\ndef sync(payload): return payload\n"
            "urlpatterns = [path('health/', views.health)]\n",
            encoding="utf-8",
        )
        (root / "routes.js").write_text("app.get('/health', healthCheck);\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "api_endpoint_inventory", {"limit": 2})
        assert ok, raw
        first = json.loads(raw)
        assert first["more"]
        ok, raw = run_tool(Workspace(temp), "api_endpoint_inventory", {
            "offset": first["next_offset"], "limit": 10, "snapshot": first["endpoint_snapshot"],
        })
        assert ok, raw
        result = first["endpoints"] + json.loads(raw)["endpoints"]
        assert ("GET", "/users/{user_id}", "get_user") in {
            (item["method"], item["path"], item["handler"]) for item in result
        }
        assert ("POST", "/sync", "sync") in {
            (item["method"], item["path"], item["handler"]) for item in result
        }
        assert ("PUT", "/sync", "sync") in {
            (item["method"], item["path"], item["handler"]) for item in result
        }
        assert ("ANY", "health/", "views.health") in {
            (item["method"], item["path"], item["handler"]) for item in result
        }
        assert ("GET", "/health", "healthCheck") in {
            (item["method"], item["path"], item["handler"]) for item in result
        }


def test_api_endpoint_inventory_rejects_stale_snapshots_and_bounds_pages():
    with tempfile.TemporaryDirectory() as temp:
        file = Path(temp) / "app.py"
        file.write_text("@app.get('/x')\ndef x(): pass\n", encoding="utf-8")
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "api_endpoint_inventory", {})
        assert ok, raw
        snapshot = json.loads(raw)["endpoint_snapshot"]
        file.write_text("@app.get('/y')\ndef y(): pass\n", encoding="utf-8")
        ok, error = run_tool(workspace, "api_endpoint_inventory", {"offset": 1, "snapshot": snapshot})
        assert not ok
        assert "geändert" in error
        ok, error = run_tool(workspace, "api_endpoint_inventory", {"limit": 0})
        assert not ok
        assert "limit" in error


def test_coding_conventions_inventory_collects_explicit_rules_and_observations():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / ".editorconfig").write_text("[*]\nindent_style = space\nindent_size = 4\n", encoding="utf-8")
        (root / "pyproject.toml").write_text("[tool.ruff]\nline-length = 99\n", encoding="utf-8")
        (root / "package.json").write_text('{"prettier":{"singleQuote":true}}', encoding="utf-8")
        (root / "CONTRIBUTING.md").write_text("Use snake_case for function names.\n", encoding="utf-8")
        (root / "main.py").write_text("def snake_name(): pass\nclass GreatThing: pass\n", encoding="utf-8")
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "coding_conventions_inventory", {"limit": 2})
        assert ok, raw
        first = json.loads(raw)
        assert first["more"]
        ok, raw = run_tool(workspace, "coding_conventions_inventory", {
            "offset": first["next_offset"], "limit": 50, "snapshot": first["conventions_snapshot"],
        })
        assert ok, raw
        result = first["items"] + json.loads(raw)["items"]
        assert any(item.get("rule") == "indent_size" and item.get("value") == "4" for item in result)
        assert any(item.get("rule") == "line-length" and item.get("value") == "99" for item in result)
        assert any(item.get("rule") == "singleQuote" and item.get("value") == "true" for item in result)
        assert any(item["kind"] == "convention_document" for item in result)
        observations = json.loads(raw)["identifier_style_observations"]
        assert {item["style"] for item in observations} >= {"snake_case", "PascalCase"}


def test_coding_conventions_inventory_rejects_stale_snapshots_and_reports_conflicts_as_sources():
    with tempfile.TemporaryDirectory() as temp:
        file = Path(temp) / ".editorconfig"
        file.write_text("[*]\nindent_size=2\n", encoding="utf-8")
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "coding_conventions_inventory", {})
        assert ok, raw
        snapshot = json.loads(raw)["conventions_snapshot"]
        file.write_text("[*]\nindent_size=8\n", encoding="utf-8")
        ok, error = run_tool(workspace, "coding_conventions_inventory", {
            "offset": 1, "snapshot": snapshot,
        })
        assert not ok
        assert "geändert" in error


def test_documentation_analysis_checks_links_and_compares_api_routes():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "docs").mkdir()
        (root / "README.md").write_text(
            "# Start\n[Guide](docs/guide.md#install)\n[Missing](missing.md)\n"
            "GET /api/users/{id}\n",
            encoding="utf-8",
        )
        (root / "docs" / "guide.md").write_text("# Install\n", encoding="utf-8")
        (root / "openapi.yaml").write_text(
            "openapi: 3.0.0\npaths:\n  /documented-only:\n    get:\n      responses: {}\n",
            encoding="utf-8",
        )
        (root / "api.py").write_text(
            "@app.get('/api/users/{user_id}')\ndef users(user_id): pass\n"
            "@app.post('/submit')\ndef submit(): pass\n",
            encoding="utf-8",
        )
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "documentation_analysis", {"limit": 1})
        assert ok, raw
        first = json.loads(raw)
        assert first["more"]
        all_findings = list(first["findings"])
        while first["more"]:
            ok, raw = run_tool(workspace, "documentation_analysis", {
                "offset": first["next_offset"], "limit": 20,
                "snapshot": first["documentation_snapshot"],
            })
            assert ok, raw
            first = json.loads(raw)
            all_findings.extend(first["findings"])
        assert any(item["kind"] == "broken_link" and "missing.md" in item["target"] for item in all_findings)
        assert any(item["kind"] == "source_route_undocumented" and item["route"] == "/submit" for item in all_findings)
        assert any(item["kind"] == "documented_route_unmatched" and item["route"] == "/documented-only" for item in all_findings)
        assert first["source_route_index_complete"]


def test_documentation_analysis_rejects_stale_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        doc = Path(temp) / "README.md"
        doc.write_text("# One\n", encoding="utf-8")
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "documentation_analysis", {})
        assert ok, raw
        snapshot = json.loads(raw)["documentation_snapshot"]
        doc.write_text("# Two\n", encoding="utf-8")
        ok, error = run_tool(workspace, "documentation_analysis", {"offset": 1, "snapshot": snapshot})
        assert not ok
        assert "geändert" in error


def test_inventory_detects_content_language_in_extensionless_source():
    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "orphan").write_text(
            "def calculate(value):\n    return value + 1\n", encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["content_language_file_counts"] == {"Python": 1}
    assert result["content_language_evidence"][0]["path"] == "orphan"
    assert result["content_language_evidence"][0]["language"] == "Python"
    assert result["content_detection_complete"]
    assert "Python" in result["content_detection_grammars"]


def test_inventory_keeps_ambiguous_content_language_candidates_unresolved():
    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "source.txt").write_text(
            "int main(void) { return 0; }\n", encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["content_language_file_counts"] == {}
    candidates = result["content_language_ambiguous"][0]["candidates"]
    assert "C" in candidates
    assert "C++" in candidates


def test_inventory_uses_typescript_syntax_to_resolve_javascript_grammar_overlap():
    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "module.txt").write_text(
            "export function normalize(value: string): string { return value.trim(); }\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["content_language_file_counts"] == {"TypeScript": 1}


def test_inventory_reports_incomplete_content_detection_when_candidate_is_oversized():
    import project_intelligence

    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "large.txt").write_text("def function(): pass\n" * 30, encoding="utf-8")
        with patch.object(project_intelligence, "_CONTENT_MAX_FILE_BYTES", 16):
            ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    result = json.loads(raw)
    assert not result["content_detection_complete"]
    assert result["content_detection_skipped_large"] == 1


def test_content_language_detection_handles_brace_heavy_prose_without_regex_backtracking():
    import project_intelligence

    prose = ("optional dependency {name: unresolved module\n" * 2500).encode("utf-8")
    candidates, error = project_intelligence._content_language_candidates(prose)

    assert error is None
    assert "CSS" not in candidates


def test_project_analysis_offers_inventory_tool():
    with tempfile.TemporaryDirectory() as temp:
        schemas = Agent(None, Workspace(temp), "test")._tools_for_task("Analysiere das Projekt")
        assert "project_inventory" in {item["function"]["name"] for item in schemas}
        inventory = next(item for item in schemas if item["function"]["name"] == "project_inventory")
        assert "content_language_ambiguous" in inventory["function"]["description"]
        assert "configuration_evidence" in inventory["function"]["description"]
        config_schemas = Agent(None, Workspace(temp), "test")._tools_for_task(
            "Finde alle Konfigurationsdateien im Projekt",
        )
        assert "project_inventory" in {
            item["function"]["name"] for item in config_schemas
        }
        assert "configuration_offset" in inventory["function"]["parameters"]["properties"]
        dependency_schemas = Agent(None, Workspace(temp), "test")._tools_for_task(
            "Erstelle ein Dependency Mapping für das Projekt",
        )
        assert "project_inventory" in {
            item["function"]["name"] for item in dependency_schemas
        }
        assert "dependency_offset" in inventory["function"]["parameters"]["properties"]


def test_inventory_discovers_configurations_and_reports_scope_without_values():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / ".env").write_text("API_TOKEN=secret-value\n", encoding="utf-8")
        (root / "frontend").mkdir()
        (root / "frontend" / "vite.config.ts").write_text(
            "export default {}\n", encoding="utf-8",
        )
        (root / "frontend" / "package.json").write_text(
            '{"private":true}\n', encoding="utf-8",
        )
        (root / "frontend" / "data.json").write_text(
            '{"ordinary":"data"}\n', encoding="utf-8",
        )

        ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    assert "secret-value" not in raw
    result = json.loads(raw)
    evidence = {row["path"]: row for row in result["configuration_evidence"]}
    assert set(evidence) == {".env", "frontend/vite.config.ts"}
    assert evidence[".env"]["scope"] == "runtime environment"
    assert evidence["frontend/vite.config.ts"]["scope"] == "Vite build and development server"
    assert evidence["frontend/vite.config.ts"]["directory_scope"] == "frontend"
    manifest = next(row for row in result["manifests"] if row["path"] == "frontend/package.json")
    assert manifest["tool"] == "Node package manifest"
    assert manifest["ecosystem"] == "Node.js"
    assert result["configuration_count_observed"] == 2
    assert result["configuration_coverage_complete"]


def test_inventory_paginates_configuration_evidence_against_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "config.toml").write_text("x = 1\n", encoding="utf-8")
        (root / "settings.yaml").write_text("x: 1\n", encoding="utf-8")
        (root / "application.ini").write_text("[app]\nx=1\n", encoding="utf-8")
        ok, first_raw = run_tool(Workspace(temp), "project_inventory", {
            "configuration_limit": 1,
        })
        assert ok, first_raw
        first = json.loads(first_raw)
        assert first["configuration_count_observed"] == 3
        assert first["configuration_evidence_truncated"]
        assert not first["configuration_coverage_complete"]
        second_ok, second_raw = run_tool(Workspace(temp), "project_inventory", {
            "configuration_offset": 2,
            "configuration_limit": 1,
            "snapshot": first["inventory_snapshot"],
        })

    assert second_ok, second_raw
    second = json.loads(second_raw)
    assert second["configuration_coverage_complete"]
    assert second["configuration_offset"] == 2
    assert [row["path"] for row in second["configuration_evidence"]] == [
        "settings.yaml",
    ]


def test_inventory_requires_snapshot_for_configuration_pagination():
    with tempfile.TemporaryDirectory() as temp:
        ok, result = run_tool(Workspace(temp), "project_inventory", {
            "configuration_offset": 1,
        })
    assert not ok
    assert "snapshot" in result


def test_inventory_does_not_open_hidden_extensionless_configuration_for_shebang():
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as temp:
        env_file = Path(temp) / ".env"
        env_file.write_text("API_TOKEN=do-not-read\n", encoding="utf-8")
        original_open = Path.open

        def refuse_env(path, *args, **kwargs):
            if path.name == ".env":
                raise PermissionError("configuration contents must not be read")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", new=refuse_env):
            ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["shebang_read_errors"] == 0
    assert result["configuration_evidence"][0]["path"] == ".env"


def test_inventory_maps_declared_node_dependencies_and_redacts_external_urls():
    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "package.json").write_text(json.dumps({
            "name": "sample-app",
            "dependencies": {
                "react": "^19.0.0",
                "private-lib": "git+https://user:secret@example.invalid/repo.git",
            },
            "devDependencies": {"vitest": "^3.0.0"},
        }), encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    assert "secret" not in raw
    rows = json.loads(raw)["dependency_evidence"]
    assert {(row["declaring_project"], row["name"], row["section"], row["requirement"])
            for row in rows} == {
        ("sample-app", "react", "dependencies", "^19.0.0"),
        ("sample-app", "private-lib", "dependencies", ""),
        ("sample-app", "vitest", "devDependencies", "^3.0.0"),
    }
    private = next(row for row in rows if row["name"] == "private-lib")
    assert private["source_kind"] == "external_reference"
    assert private["relationship"] == "declares"


def test_inventory_maps_python_dependencies_markers_and_optional_groups():
    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "pyproject.toml").write_text(
            '[project]\nname = "sample-python"\n'
            'dependencies = ["httpx[http2]>=0.27; python_version >= \'3.10\'", "fastapi>=0.1"]\n'
            '[project.optional-dependencies]\ntest = ["pytest>=8"]\n',
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    result = json.loads(raw)
    rows = result["dependency_evidence"]
    assert {(row["name"], row["section"]) for row in rows} == {
        ("httpx", "project.dependencies"),
        ("fastapi", "project.dependencies"),
        ("pytest", "project.optional-dependencies.test"),
    }
    httpx = next(row for row in rows if row["name"] == "httpx")
    assert httpx["marker"] == "python_version >= \"3.10\""
    assert httpx["extras"] == ["http2"]
    assert result["dependency_coverage_complete"]


def test_inventory_paginates_dependency_evidence_against_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "package.json").write_text(json.dumps({
            "dependencies": {"alpha": "^1", "beta": "^2", "gamma": "^3"},
        }), encoding="utf-8")
        ok, first_raw = run_tool(Workspace(temp), "project_inventory", {
            "dependency_limit": 1,
        })
        assert ok, first_raw
        first = json.loads(first_raw)
        assert first["dependency_count_observed"] == 3
        assert first["dependency_evidence_truncated"]
        assert not first["dependency_coverage_complete"]
        second_ok, second_raw = run_tool(Workspace(temp), "project_inventory", {
            "dependency_offset": 1,
            "dependency_limit": 1,
            "snapshot": first["inventory_snapshot"],
        })

    assert second_ok, second_raw
    second = json.loads(second_raw)
    assert second["dependency_evidence"][0]["name"] == "beta"
    assert second["dependency_offset"] == 1
    assert not second["dependency_coverage_complete"]


def test_inventory_rejects_dependency_cursor_without_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        ok, raw = run_tool(Workspace(temp), "project_inventory", {
            "dependency_offset": 1,
        })
    assert not ok
    assert "snapshot" in raw


def test_inventory_marks_large_dependency_manifest_as_incomplete():
    import project_intelligence
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "package.json").write_text(json.dumps({
            "dependencies": {"react": "^19"},
        }), encoding="utf-8")
        with patch.object(project_intelligence, "_DEPENDENCY_MAX_FILE_BYTES", 8):
            ok, raw = run_tool(Workspace(temp), "project_inventory", {})

    assert ok, raw
    result = json.loads(raw)
    assert not result["dependency_coverage_complete"]
    assert result["dependency_files_scanned"] == 0
    assert result["dependency_errors"][0]["error"] == "manifest_too_large"


def test_inventory_reports_frameworks_with_manifest_evidence_and_invalid_files():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "client").mkdir()
        (root / "broken").mkdir()
        (root / "client" / "package.json").write_text(json.dumps({
            "dependencies": {"react": "^19.0.0", "unrelated": "1"},
            "devDependencies": {"vite": "^6"},
        }), encoding="utf-8")
        (root / "broken" / "package.json").write_text("{invalid", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert {(f["framework"], f["path"], f["section"]) for f in result["framework_evidence"]} == {
            ("React", "client/package.json", "dependencies"),
            ("Vite", "client/package.json", "devDependencies"),
        }
        assert result["framework_errors"][0]["path"] == "broken/package.json"
        assert "partial" in result["framework_coverage"]


def test_inventory_reports_python_frameworks_from_project_dependencies():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "pyproject.toml").write_text(
            '[project]\nname = "demo"\ndependencies = ["fastapi>=0.100"]\n'
            '[project.optional-dependencies]\ntest = ["pytest>=8"]\n', encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert {(f["framework"], f["section"]) for f in result["framework_evidence"]} == {
            ("FastAPI", "project.dependencies"), ("pytest", "project.optional-dependencies.test"),
        }


def test_inventory_reports_dynamic_python_dependencies_as_unresolved():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "pyproject.toml").write_text(
            '[project]\nname = "demo"\ndynamic = ["dependencies"]\n', encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["framework_errors"][0]["error"] == "dynamic_dependencies_not_resolved"


def test_inventory_reports_requirements_evidence_and_unresolved_includes():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "requirements.txt").write_text(
            "# app\nDjango>=4.2 # web\n-r extras.txt\n", encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["framework_evidence"][0]["framework"] == "Django"
        assert result["framework_evidence"][0]["section"] == "line 2"
        assert result["framework_errors"][0]["error"] == "unsupported_requirements_entries"


def test_inventory_normalizes_python_package_names():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "requirements.txt").write_text("Django.Rest_Framework>=3\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        item = json.loads(raw)["framework_evidence"][0]
        assert item["framework"] == "Django REST framework"
        assert item["dependency"] == "django-rest-framework"


def test_inventory_preserves_conditional_requirement_metadata():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "requirements.txt").write_text(
            'fastapi[standard]>=0.100; python_version >= "3.10"\n', encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        item = json.loads(raw)["framework_evidence"][0]
        assert "python_version" in item["marker"]
        assert item["extras"] == "standard"
        assert "not evaluated" in json.loads(raw)["framework_coverage"]


def test_inventory_reports_poetry_dependency_groups():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "pyproject.toml").write_text(
            '[tool.poetry.dependencies]\npython = "^3.11"\ndjango = "^5.0"\n'
            '[tool.poetry.group.test.dependencies]\npytest = {version = "^8", optional = true}\n',
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert {(f["framework"], f["section"], f["version"]) for f in result["framework_evidence"]} == {
            ("Django", "tool.poetry.dependencies", "^5.0"),
            ("pytest", "tool.poetry.group.test.dependencies", "^8"),
        }
        assert next(f for f in result["framework_evidence"] if f["framework"] == "pytest")["optional"] == "True"


def test_inventory_does_not_expose_credentials_in_poetry_source():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "pyproject.toml").write_text(
            '[tool.poetry.dependencies]\nfastapi = {git = "https://user:secret@example.test/repo"}\n',
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        assert "secret" not in raw
        assert json.loads(raw)["framework_evidence"][0]["source_kind"] == "git"


def test_inventory_does_not_expose_credentials_in_node_dependency():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "package.json").write_text(json.dumps({
            "dependencies": {"react": "git+https://user:secret@example.test/repo"},
        }), encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        assert "secret" not in raw
        item = json.loads(raw)["framework_evidence"][0]
        assert item["source_kind"] == "external_reference"
        assert item["version"] == ""


def test_inventory_reports_malformed_dependency_sections():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text('{"dependencies": []}', encoding="utf-8")
        (root / "pyproject.toml").write_text(
            '[project]\ndependencies = ["bad requirement ???"]\n', encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["framework_error_count"] == 2
        assert {e["path"] for e in result["framework_errors"]} == {"package.json", "pyproject.toml"}


def test_inventory_continues_after_invalid_dependency_entry():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text(
            json.dumps({"dependencies": [], "devDependencies": {"vite": "^6"}}), encoding="utf-8",
        )
        (root / "pyproject.toml").write_text(
            '[project]\ndependencies = ["bad requirement ???", "fastapi>=0.100"]\n', encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert {item["framework"] for item in result["framework_evidence"]} == {"Vite", "FastAPI"}
        assert result["framework_error_count"] == 2


def test_inventory_reports_invalid_node_version_without_losing_other_frameworks():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "package.json").write_text(json.dumps({
            "dependencies": {"react": None, "vue": "^3"},
        }), encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert [item["framework"] for item in result["framework_evidence"]] == ["Vue"]
        assert result["framework_errors"][0]["error"] == "invalid_requirement:dependencies"


def test_inventory_recognizes_build_and_dotnet_manifests():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        for name in ("CMakeLists.txt", "app.csproj", "build.gradle.kts", "bun.lock"):
            (root / name).write_text("", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        assert {item["tool"] for item in json.loads(raw)["manifests"]} == {
            "CMake", "MSBuild/.NET", "Gradle", "Bun",
        }


def test_requirements_file_is_not_claimed_as_specific_manager():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "requirements.txt").write_text("requests\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        assert json.loads(raw)["manifests"][0]["tool"] == "Python requirements"


def test_inventory_counts_web_shell_and_kotlin_files():
    with tempfile.TemporaryDirectory() as temp:
        for name in ("main.kt", "index.html", "style.css", "build.ps1"):
            (Path(temp) / name).write_text("", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        counts = json.loads(raw)["language_file_counts"]
        assert all(counts[name] == 1 for name in ("Kotlin", "HTML", "CSS", "PowerShell"))


def test_inventory_marks_entry_points_as_unverified_candidates():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "main.py").write_text("# not necessarily executable\n", encoding="utf-8")
        (Path(temp) / "other.py").write_text("pass\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["entry_point_count_observed"] == 1
        assert result["entry_point_candidates"][0]["path"] == "main.py"
        assert "not verified" in result["entry_point_candidates"][0]["basis"]


def test_inventory_detects_extensionless_shebang_separately():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "runner").write_text("#!/usr/bin/env python3\nprint('ok')\n", encoding="utf-8")
        (Path(temp) / "script.py").write_text("#!/usr/bin/python3\npass\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["language_file_counts"]["Python"] == 1
        assert result["shebang_language_file_counts"]["Python"] == 1
        assert result["shebang_evidence"] == [{"path": "runner", "language": "Python", "interpreter": "python3"}]
        assert result["shebang_coverage_complete"]


def test_inventory_handles_env_assignments_and_quoted_shebang_interpreter():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "runner").write_text('#!/usr/bin/env MODE=dev "python3"\n', encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        assert json.loads(raw)["shebang_language_file_counts"]["Python"] == 1


def test_inventory_handles_env_split_string_shebang():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "runner").write_text('#!/usr/bin/env -S "python3 -u"\n', encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        assert json.loads(raw)["shebang_language_file_counts"]["Python"] == 1


def test_inventory_handles_absolute_interpreter_after_env():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "runner").write_text('#!/usr/bin/env /usr/bin/python3\n', encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        assert json.loads(raw)["shebang_language_file_counts"]["Python"] == 1


def test_inventory_recognizes_versioned_python_shebang():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "runner").write_text('#!/usr/bin/python3.13\n', encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        assert json.loads(raw)["shebang_language_file_counts"]["Python"] == 1


def test_inventory_rejects_non_ascii_python_version_hint():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "runner").write_text('#!/usr/bin/python٣\n', encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["unrecognized_shebangs"] == 1


def test_inventory_marks_unknown_shebang_as_unresolved():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "runner").write_text('#!/opt/custom-interpreter\n', encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["unrecognized_shebangs"] == 1
        assert not result["shebang_coverage_complete"]
        assert result["unresolved_shebang_evidence"] == [{"path": "runner", "interpreter": "custom-interpreter"}]


def test_inventory_reports_unreadable_shebang():
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "runner").write_text("#!/bin/sh\n", encoding="utf-8")
        with patch.object(Path, "open", side_effect=PermissionError("denied")):
            ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["shebang_read_errors"] == 1
        assert not result["shebang_coverage_complete"]


def test_inventory_does_not_claim_complete_when_directory_walk_fails():
    from unittest.mock import patch
    import project_intelligence
    with tempfile.TemporaryDirectory() as temp:
        def failed_walk(*args, **kwargs):
            kwargs["onerror"](PermissionError("denied"))
            yield
        with patch.object(project_intelligence.os, "walk", failed_walk):
            ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert not ok
        assert "denied" in raw


def test_inventory_reports_manifest_output_truncation():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        for index in range(105):
            directory = root / f"package{index:03d}"
            directory.mkdir()
            (directory / "package.json").write_text("{}", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["scan_complete"]
        assert result["manifest_count_observed"] == 105
        assert 0 < len(result["manifests"]) <= 100
        assert result["manifests_truncated"]
        ok, raw = run_tool(Workspace(temp), "project_inventory", {
            "manifest_offset": result["next_manifest_offset"],
            "snapshot": result["inventory_snapshot"],
        })
        assert ok, raw
        second = json.loads(raw)
        assert len(second["manifests"]) == 105 - len(result["manifests"])
        assert not second["manifests_truncated"]
        assert not ({m["path"] for m in result["manifests"]} & {m["path"] for m in second["manifests"]})


def test_inventory_rejects_stale_manifest_pagination():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text("{}", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        snapshot = json.loads(raw)["inventory_snapshot"]
        (root / "another.py").write_text("pass", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {
            "manifest_offset": 1, "snapshot": snapshot,
        })
        assert not ok
        assert "neu beginnen" in raw


def test_inventory_snapshot_is_bound_to_workspace():
    with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
        for root in (first, second):
            (Path(root) / "package.json").write_text("{}", encoding="utf-8")
        ok, raw = run_tool(Workspace(first), "project_inventory", {})
        assert ok, raw
        snapshot = json.loads(raw)["inventory_snapshot"]
        ok, raw = run_tool(Workspace(second), "project_inventory", {"snapshot": snapshot})
        assert not ok
        assert "neu beginnen" in raw


def test_inventory_rejects_cursor_past_manifest_count():
    with tempfile.TemporaryDirectory() as temp:
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "project_inventory", {})
        assert ok, raw
        snapshot = json.loads(raw)["inventory_snapshot"]
        ok, raw = run_tool(workspace, "project_inventory", {"manifest_offset": 1, "snapshot": snapshot})
        assert not ok
        assert "manifest_offset" in raw


def test_inventory_requires_snapshot_for_continuation():
    with tempfile.TemporaryDirectory() as temp:
        ok, raw = run_tool(Workspace(temp), "project_inventory", {"manifest_offset": 1})
        assert not ok
        assert "snapshot" in raw


def test_inventory_snapshot_rejects_changed_scan_limit():
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "package.json").write_text("{}", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {"limit": 10})
        assert ok, raw
        snapshot = json.loads(raw)["inventory_snapshot"]
        ok, raw = run_tool(Workspace(temp), "project_inventory", {
            "limit": 20, "snapshot": snapshot,
        })
        assert not ok
        assert "neu beginnen" in raw


def test_inventory_snapshot_detects_growth_past_scan_limit():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "a.py").write_text("pass", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {"limit": 1})
        assert ok, raw
        snapshot = json.loads(raw)["inventory_snapshot"]
        (root / "z.py").write_text("pass", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {"limit": 1, "snapshot": snapshot})
        assert not ok
        assert "neu beginnen" in raw


def test_inventory_can_scope_scan_to_subdirectory():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "client").mkdir()
        (root / "server").mkdir()
        (root / "client" / "app.ts").write_text("", encoding="utf-8")
        (root / "server" / "app.py").write_text("", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {"path": "client"})
        assert ok, raw
        result = json.loads(raw)
        assert result["path"] == "client"
        assert result["language_file_counts"] == {"TypeScript": 1}
        ok, raw = run_tool(Workspace(temp), "project_inventory", {"path": "../"})
        assert not ok


def test_inventory_keeps_json_valid_when_manifest_paths_are_long():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        for index in range(70):
            directory = root / (f"package{index:03d}_" + "a" * 110)
            directory.mkdir()
            (directory / "package.json").write_text("{}", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "project_inventory", {})
        assert ok, raw
        result = json.loads(raw)
        assert result["manifest_count_observed"] == 70
        assert result["manifests_truncated"]
        assert len(result["manifests"]) < 70


def test_inventory_reports_unpageable_single_manifest():
    from types import SimpleNamespace
    from unittest.mock import patch
    import project_intelligence
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "package.json"
        path.write_text("{}", encoding="utf-8")
        workspace = Workspace(temp)
        original_rel = workspace.rel
        def long_rel(item):
            return "a" * 9000 + "/package.json" if Path(item) == path else original_rel(item)
        with patch.object(workspace, "rel", side_effect=long_rel):
            ok, raw = project_intelligence.project_inventory(workspace)
        assert not ok
        assert "Ausgabebudget" in raw


def test_manifest_page_is_prioritized_over_optional_shebang_evidence():
    from unittest.mock import patch
    import project_intelligence
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "package.json").write_text("{}", encoding="utf-8")
        (root / "runner").write_text("#!/bin/sh\n", encoding="utf-8")
        workspace = Workspace(temp)
        original_rel = workspace.rel
        def long_rel(item):
            path = Path(item)
            if path.name == "package.json":
                return "a" * 4000 + "/package.json"
            if path.name == "runner":
                return "b" * 4000 + "/runner"
            return original_rel(item)
        with patch.object(workspace, "rel", side_effect=long_rel):
            ok, raw = project_intelligence.project_inventory(workspace)
        assert ok, raw
        result = json.loads(raw)
        assert len(result["manifests"]) == 1
        assert result["next_manifest_offset"] == 1
