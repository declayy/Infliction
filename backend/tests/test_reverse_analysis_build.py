import sys
import unittest
import hashlib
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import build_exe


class ReverseAnalysisBuildTests(unittest.TestCase):
    def test_control_flow_graph_module_is_in_the_frozen_backend(self):
        self.assertIn("control_flow", build_exe.HIDDEN)

    def test_data_flow_analysis_module_is_in_the_frozen_backend(self):
        self.assertIn("data_flow", build_exe.HIDDEN)

    def test_cross_language_analysis_module_is_in_the_frozen_backend(self):
        self.assertIn("cross_language_analysis", build_exe.HIDDEN)

    def test_complexity_analyzer_is_in_the_frozen_backend(self):
        self.assertIn("complexity_analysis", build_exe.HIDDEN)
        self.assertIn("lizard", build_exe.HIDDEN)
        self.assertIn("lizard_ext", build_exe.COLLECT_ALL)
        self.assertIn("lizard_languages", build_exe.COLLECT_ALL)
        self.assertIn("lizard_core", build_exe.COLLECT_ALL)
        self.assertIn("lizard", build_exe.main.__code__.co_consts)
        requirements = (BACKEND / "requirements-repo-map.txt").read_text(
            encoding="utf-8",
        )
        self.assertIn("lizard==1.26.1", requirements)
        self.assertTrue(
            (BACKEND / "third_party_licenses" / "LIZARD-MIT.txt").is_file()
        )

    def test_static_call_graph_provider_and_metadata_are_in_the_frozen_backend(self):
        self.assertIn("pyan", build_exe.HIDDEN)
        self.assertIn("pyan.analyzer", build_exe.HIDDEN)
        self.assertIn({"pyan", "jinja2", "markupsafe"}, [
            set(build_exe.COLLECT_ALL[index:index + 3])
            for index in range(len(build_exe.COLLECT_ALL) - 2)
        ])
        self.assertIn("pyan3", build_exe.main.__code__.co_consts)
        self.assertIn("--copy-metadata", build_exe.main.__code__.co_consts)
        requirements = (BACKEND / "requirements-repo-map.txt").read_text(encoding="utf-8")
        self.assertIn("pyan3==2.9.0", requirements)
        self.assertIn("Jinja2==3.1.6", requirements)
        self.assertIn("MarkupSafe==3.0.3", requirements)
        for license_name in (
            "PYAN-GPL-2.0.md", "JINJA2-BSD-3-CLAUSE.txt", "MARKUPSAFE-BSD-3-CLAUSE.txt",
        ):
            self.assertTrue((BACKEND / "third_party_licenses" / license_name).is_file())

    def test_frozen_build_requires_all_repo_map_runtime_modules(self):
        expected = {
            "aider", "grep_ast", "diskcache", "networkx", "pathspec",
            "tree_sitter", "tree_sitter_language_pack", "scipy", "numpy",
        }
        self.assertTrue(expected.issubset(build_exe.REQUIRED_PROJECT_ANALYSIS_MODULES))
        self.assertIn("aider", build_exe.COLLECT_DATA)
        self.assertIn("grep_ast", build_exe.COLLECT_DATA)
        requirements = (BACKEND / "requirements-repo-map.txt").read_text(encoding="utf-8")
        self.assertNotIn("--no-deps", requirements)
        self.assertIn("aider-chat @ git+https://github.com/Aider-AI/aider.git", requirements)

    def test_frozen_build_requires_and_bundles_lua_runtime(self):
        self.assertIn("lupa", build_exe.HIDDEN)
        self.assertIn("lupa", build_exe.COLLECT_ALL)
        self.assertIn("lupa", build_exe.REQUIRED_LUA_MODULES)
        self.assertTrue(any(
            "requirements-lua.txt" in str(value)
            for value in build_exe.main.__code__.co_consts
        ))
        self.assertTrue(any(
            "--no-deps -r requirements-repo-map.txt" in str(value)
            for value in build_exe.main.__code__.co_consts
        ))
        requirements = (BACKEND / "requirements-lua.txt").read_text(encoding="utf-8")
        self.assertIn("lupa==2.8", requirements)
        self.assertTrue(
            (BACKEND / "third_party_licenses" / "LUPA-MIT.txt").is_file()
        )

    def test_python_dap_runtime_is_pinned_and_built_as_a_sidecar(self):
        self.assertIn("debug_adapter", build_exe.HIDDEN)
        self.assertIn("debugpy", build_exe.REQUIRED_DAP_MODULES)
        requirements = (BACKEND / "requirements-debug-adapter.txt").read_text(encoding="utf-8")
        self.assertIn("debugpy==1.8.22", requirements)
        self.assertTrue((BACKEND / "dap_python_adapter.py").is_file())
        self.assertTrue((BACKEND / "third_party_licenses" / "DEBUGPY-MIT.txt").is_file())
        notices = (BACKEND / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("debugpy 1.8.22", notices)
        package = (BACKEND.parent / "frontend" / "package.json").read_text(encoding="utf-8")
        self.assertIn("Infliction-DAP-Python.exe", package)
        workflow = (BACKEND.parent / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("requirements-debug-adapter.txt", workflow)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            backend, dist, build = root / "backend", root / "dist", root / "build"
            backend.mkdir()
            dist.mkdir()
            launcher = backend / "dap_python_adapter.py"
            launcher.write_text("from debugpy.adapter.__main__ import main\n", encoding="utf-8")

            def fake_run(command, cwd):
                (dist / "Infliction-DAP-Python.exe").write_bytes(b"x" * 1_000_001)
                return SimpleNamespace(returncode=0)

            with patch.object(build_exe, "BACKEND", backend), \
                    patch.object(build_exe, "DIST", dist), \
                    patch.object(build_exe, "BUILD", build), \
                    patch.object(build_exe.subprocess, "run", side_effect=fake_run) as run:
                self.assertEqual(build_exe.build_python_dap_adapter(), 0)
            command = run.call_args.args[0]
            self.assertIn("--collect-all", command)
            self.assertIn("debugpy", command)
            self.assertIn("--hidden-import", command)
            self.assertIn("debugpy.adapter.__main__", command)

    def test_schema_validator_is_included_in_frozen_backend(self):
        self.assertIn("schema_validation", build_exe.HIDDEN)
        self.assertIn("jsonschema", build_exe.COLLECT_ALL)
        self.assertIn("referencing", build_exe.COLLECT_ALL)
        self.assertIn("jsonschema._format", build_exe.HIDDEN)
        self.assertIn("ecma_regex", build_exe.COLLECT_ALL)
        self.assertIn("regex", build_exe.COLLECT_ALL)
        self.assertIn("tzdata", build_exe.COLLECT_ALL)
        requirements = (BACKEND / "requirements-json-schema.txt").read_text(
            encoding="utf-8",
        )
        self.assertIn("jsonschema[format-nongpl]==4.26.0", requirements)
        self.assertIn("ecma-regex[regex]==0.1.0", requirements)
        self.assertIn("regex==2026.11.25", requirements)
        self.assertIn("tzdata==2026.6", requirements)

    def test_non_package_schema_modules_are_hidden_imports_not_collected_as_packages(self):
        for module in ("jsonpointer", "rfc3339_validator", "rfc3986_validator"):
            self.assertIn(module, build_exe.HIDDEN)
            self.assertNotIn(module, build_exe.COLLECT_ALL)

    def test_optional_angr_mcp_integration_is_excluded_from_frozen_backend(self):
        self.assertNotIn("angr", build_exe.COLLECT_ALL)
        self.assertIn("angr", build_exe.HIDDEN)
        hook = (BACKEND / "pyinstaller_hooks" / "hook-angr.py").read_text(
            encoding="utf-8",
        )
        self.assertIn('"angr"', hook)
        self.assertIn('_OPTIONAL_COMPONENTS = ("angr.mcp", "angr.angrdb")', hook)
        self.assertIn('"angr.angrdb"', hook)
        self.assertIn('name.startswith(prefix + ".")', hook)
        self.assertIn("--additional-hooks-dir", build_exe.main.__code__.co_consts)

    def test_gguf_runtime_inspector_is_included_in_frozen_backend(self):
        self.assertIn("gguf_inspector", build_exe.HIDDEN)

    def test_llama_cpp_runtime_manager_is_included_in_frozen_backend(self):
        self.assertIn("llama_cpp_runtime", build_exe.HIDDEN)

    def test_architecture_decision_store_is_included_in_frozen_backend(self):
        self.assertIn("architecture_decisions", build_exe.HIDDEN)

    def test_binary_analysis_runtime_is_declared_and_collected(self):
        requirements = (BACKEND / "requirements-reverse-analysis.txt").read_text(
            encoding="utf-8",
        )
        required_packages = {
            "angr", "lief", "pefile", "pythonnet", "unicorn", "z3-solver",
            "capstone", "keystone-engine",
        }
        declared = {
            line.split(">=", 1)[0].split("==", 1)[0].split("=", 1)[0].strip()
            for line in requirements.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        collected = set(build_exe.COLLECT_ALL)

        self.assertLessEqual(required_packages, declared)
        self.assertTrue({
            "lief", "z3", "pyvex", "bitstring", "bitarray", "unicorn",
            "pythonnet", "clr_loader",
            "capstone", "keystone",
        }.issubset(collected))
        angr_hook = (BACKEND / "pyinstaller_hooks" / "hook-angr.py").read_text(
            encoding="utf-8",
        )
        self.assertIn('collect_submodules("angr", filter=_include_submodule)', angr_hook)
        self.assertNotIn("claripy", build_exe.HIDDEN)

    def test_pdf_runtime_is_declared_and_collected_for_frozen_backend(self):
        requirements = (BACKEND / "requirements-document-processing.txt").read_text(
            encoding="utf-8",
        )
        declared = {
            line.split(">=", 1)[0].split("==", 1)[0].split("=", 1)[0].strip()
            for line in requirements.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertTrue({"pdfplumber", "python-docx", "openpyxl", "python-pptx"} <= declared)
        for module in ("pdfplumber", "pdfminer", "docx", "openpyxl", "pptx", "lxml", "PIL"):
            self.assertIn(module, build_exe.HIDDEN)
            self.assertIn(module, build_exe.COLLECT_ALL)

    def test_dotnet_toolkit_assemblies_are_included_in_backend_bundle(self):
        vendor_dir = BACKEND / "vendor" / "dotnet"
        self.assertTrue((vendor_dir / "dnlib.dll").is_file())
        self.assertTrue((vendor_dir / "AsmResolver.DotNet.dll").is_file())
        self.assertIn("vendor", build_exe.BUNDLED_DATA_DIRS)

    def test_ilspy_native_aot_tool_and_license_are_in_the_verified_bundle(self):
        ilspy = BACKEND / "vendor" / "re_tools" / "ilspycmd" / "ilspycmd.exe"
        license_path = BACKEND / "vendor" / "re_tools" / "ilspycmd" / "LICENSE-MIT.txt"
        self.assertIn(ilspy, build_exe.REQUIRED_ANALYSIS_TOOLS)
        self.assertIn(ilspy, build_exe.ANALYSIS_TOOL_SHA256)
        self.assertTrue(license_path.is_file())

    def test_ripgrep_binary_and_license_are_in_the_verified_bundle(self):
        rg = BACKEND / "vendor" / "re_tools" / "ripgrep" / "rg.exe"
        self.assertIn(rg, build_exe.BUNDLED_TOOL_SHA256)
        self.assertTrue((rg.parent / "COPYING").is_file())
        self.assertTrue((rg.parent / "LICENSE-MIT").is_file())
        self.assertTrue((rg.parent / "UNLICENSE").is_file())
        self.assertIn("vendor", build_exe.BUNDLED_DATA_DIRS)

    def test_reverse_tool_bundles_are_checked_against_release_hashes(self):
        with tempfile.TemporaryDirectory() as td:
            binary = Path(td) / "floss.exe"
            binary.write_bytes(b"verified FLOSS release")
            digest = hashlib.sha256(binary.read_bytes()).hexdigest()

            self.assertEqual(
                build_exe.verify_analysis_tool_binaries({binary: digest}), [],
            )
            binary.write_bytes(b"modified FLOSS release")
            errors = build_exe.verify_analysis_tool_binaries({binary: digest})

        self.assertEqual(len(errors), 1)
        self.assertIn("SHA-256", errors[0])

    def test_own_source_bundle_excludes_tests_work_and_runtime_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            backend = root / "work" / "repo" / "source-backend"
            frontend = root / "work" / "repo" / "source-frontend"
            build = root / "work" / "repo" / "build"
            for relative, content in {
                "agent.py": "production source",
                "tests/test_agent.py": "test fixture",
                "qa/eval.py": "evaluation harness",
                "work/sample/app.py": "generated test project",
                ".infliction/plan-state.json": "transient state",
                "vendor/package.json": "dependency metadata",
            }.items():
                path = backend / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            renderer = frontend / "renderer" / "app.js"
            renderer.parent.mkdir(parents=True, exist_ok=True)
            renderer.write_text("production renderer", encoding="utf-8")

            with (
                patch.object(build_exe, "BACKEND", backend),
                patch.object(build_exe, "FRONTEND", frontend),
                patch.object(build_exe, "BUILD", build),
            ):
                staged = build_exe.stage_own_source()

            self.assertEqual(
                (staged / "backend" / "agent.py").read_text(encoding="utf-8"),
                "production source",
            )
            self.assertEqual(
                (staged / "frontend" / "renderer" / "app.js").read_text(encoding="utf-8"),
                "production renderer",
            )
            for excluded in (
                "tests/test_agent.py", "qa/eval.py", "work/sample/app.py",
                ".infliction/plan-state.json", "vendor/package.json",
            ):
                self.assertFalse((staged / "backend" / excluded).exists(), excluded)


if __name__ == "__main__":
    unittest.main()
