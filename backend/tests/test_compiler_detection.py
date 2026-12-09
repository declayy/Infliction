from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from compiler_detection import _discover_visual_studio_toolsets, detect_compilers


class CompilerDetectionTests(unittest.TestCase):
    def test_detects_gcc_version_and_default_target_without_claiming_more_targets(self):
        def fake_run(argv, timeout=0):
            if argv[-1] == "--version":
                return "gcc (MinGW-W64) 14.2.0\nCopyright\n"
            if argv[-1] == "-dumpmachine":
                return "x86_64-w64-mingw32\n"
            raise AssertionError(argv)

        def fake_which(name):
            return r"C:\Tools\mingw\bin\gcc.exe" if name in {"gcc", "gcc.exe"} else None

        with patch("compiler_detection.shutil.which", side_effect=fake_which), \
             patch("compiler_detection._run_command", side_effect=fake_run), \
             patch("compiler_detection._discover_visual_studio_toolsets", return_value=[]):
            result = detect_compilers(platform_name="Windows")

        compilers = [row for row in result["compilers"] if row["family"] == "GNU C"]
        self.assertEqual(len(compilers), 1)
        self.assertIn("14.2.0", compilers[0]["version"])
        self.assertEqual(compilers[0]["default_target"], "x86_64-w64-mingw32")
        self.assertEqual(compilers[0]["target_architectures"], ["x86_64"])
        self.assertEqual(compilers[0]["target_architecture_scope"], "default_target_only")

    def test_reports_clang_backend_architectures_separately_from_default_target(self):
        def fake_run(argv, timeout=0):
            if argv[-1] == "--version":
                return "clang version 19.1.0\nTarget: x86_64-pc-windows-msvc\n"
            if argv[-1] == "-print-targets":
                return "Registered Targets:\n    aarch64 - AArch64\n    x86-64 - 64-bit X86\n"
            raise AssertionError(argv)

        with patch("compiler_detection.shutil.which", side_effect=lambda name: r"C:\LLVM\bin\clang.exe" if name in {"clang", "clang.exe"} else None), \
             patch("compiler_detection._run_command", side_effect=fake_run), \
             patch("compiler_detection._discover_visual_studio_toolsets", return_value=[]):
            result = detect_compilers(platform_name="Windows")

        row = next(item for item in result["compilers"] if item["family"] == "Clang")
        self.assertEqual(row["default_target"], "x86_64-pc-windows-msvc")
        self.assertEqual(row["target_architectures"], ["aarch64", "x86_64"])
        self.assertEqual(row["target_architecture_scope"], "compiler_backends")

    def test_go_reports_default_and_toolchain_supported_architectures_distinctly(self):
        def fake_run(argv, timeout=0):
            if argv[1:] == ["version"]:
                return "go version go1.24.0 windows/amd64\n"
            if argv[1:] == ["env", "GOOS", "GOARCH"]:
                return "windows\namd64\n"
            if argv[1:] == ["tool", "dist", "list"]:
                return "windows/amd64\nlinux/arm64\nlinux/386\n"
            raise AssertionError(argv)

        with patch("compiler_detection.shutil.which", side_effect=lambda name: r"C:\Go\bin\go.exe" if name == "go" else None), \
             patch("compiler_detection._run_command", side_effect=fake_run), \
             patch("compiler_detection._discover_visual_studio_toolsets", return_value=[]):
            result = detect_compilers(platform_name="Windows")

        row = next(item for item in result["compilers"] if item["family"] == "Go")
        self.assertEqual(row["default_target"], "windows/amd64")
        self.assertEqual(row["target_architectures"], ["aarch64", "x86", "x86_64"])
        self.assertEqual(row["target_architecture_scope"], "go_supported_targets")
        self.assertEqual(row["target_variants"], ["windows/amd64", "linux/arm64", "linux/386"])

    def test_rust_reports_only_installed_rustup_targets(self):
        def fake_run(argv, timeout=0):
            if argv[1:] == ["--version", "--verbose"]:
                return "rustc 1.83.0 (90b35a623 2024-11-26)\nhost: x86_64-pc-windows-msvc\n"
            if argv[1:] == ["target", "list", "--installed"]:
                return "x86_64-pc-windows-msvc\naarch64-pc-windows-msvc\n"
            raise AssertionError(argv)

        def fake_which(name):
            return {"rustc": r"C:\Rust\bin\rustc.exe", "rustup": r"C:\Rust\bin\rustup.exe"}.get(name)

        with patch("compiler_detection.shutil.which", side_effect=fake_which), \
             patch("compiler_detection._run_command", side_effect=fake_run), \
             patch("compiler_detection._discover_visual_studio_toolsets", return_value=[]):
            result = detect_compilers(platform_name="Windows")

        row = next(item for item in result["compilers"] if item["family"] == "Rust")
        self.assertEqual(row["default_target"], "x86_64-pc-windows-msvc")
        self.assertEqual(row["target_architectures"], ["aarch64", "x86_64"])
        self.assertEqual(row["target_architecture_scope"], "installed_rust_targets")
        self.assertEqual(len(row["target_variants"]), 2)

    def test_visual_studio_toolsets_are_found_without_developer_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vswhere = root / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
            vswhere.parent.mkdir(parents=True)
            vswhere.write_bytes(b"stub")
            install = root / "VS" / "BuildTools"
            toolset = install / "VC" / "Tools" / "MSVC" / "14.42.34433" / "bin"
            targets = [toolset / "Hostx64" / "x64" / "cl.exe",
                       toolset / "Hostx64" / "x86" / "cl.exe"]
            for path in targets:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"stub")

            def fake_run(argv, timeout=0):
                if Path(argv[0]) == vswhere:
                    return str(install)
                if Path(argv[0]).name.casefold() == "cl.exe":
                    return "Microsoft C/C++ Optimizing Compiler Version 19.42.34433 for x64\n"
                raise AssertionError(argv)

            with patch.dict("os.environ", {"ProgramFiles(x86)": str(root)}, clear=False), \
                 patch("compiler_detection._run_command", side_effect=fake_run):
                rows = _discover_visual_studio_toolsets()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["toolset_version"], "14.42.34433")
        self.assertEqual(rows[0]["target_architectures"], ["x86", "x86_64"])
        self.assertEqual(rows[0]["target_architecture_scope"], "installed_toolset_variants")

    def test_msvc_version_is_normalized_from_localized_compiler_output(self):
        from compiler_detection import _first_version_line

        value = _first_version_line(
            "Microsoft (R) C/C++-Optimierungscompiler Version 19.44.35230 f\x81r x64\n",
            "MSVC",
        )

        self.assertEqual(value, "MSVC compiler version 19.44.35230")
        self.assertTrue(value.isascii())

    def test_dotnet_host_without_sdk_is_not_counted_as_a_compiler(self):
        with patch("compiler_detection.shutil.which", side_effect=lambda name: r"C:\dotnet\dotnet.exe" if name == "dotnet" else None), \
             patch("compiler_detection._run_command", return_value=""), \
             patch("compiler_detection._discover_visual_studio_toolsets", return_value=[]):
            result = detect_compilers(platform_name="Windows")

        self.assertEqual(result["detected_count"], 0)
        self.assertEqual(result["compilers"], [])
        self.assertEqual(result["toolchain_hosts"][0]["family"], ".NET CLI Host")
        self.assertEqual(result["toolchain_hosts"][0]["probe_status"], "host_found_sdk_not_reported")

    def test_command_probe_uses_fixed_argv_without_a_shell_or_stdin(self):
        from compiler_detection import _run_command

        completed = type("Completed", (), {"stdout": "clang version 19", "stderr": "", "returncode": 0})()
        with patch("compiler_detection.subprocess.run", return_value=completed) as run:
            output = _run_command([r"C:\LLVM\bin\clang.exe", "--version"])

        self.assertEqual(output, "clang version 19")
        self.assertEqual(run.call_args.args[0], [r"C:\LLVM\bin\clang.exe", "--version"])
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertIs(run.call_args.kwargs["stdin"], __import__("subprocess").DEVNULL)
        self.assertLessEqual(run.call_args.kwargs["timeout"], 2.5)

    def test_compiler_family_uses_reported_driver_instead_of_executable_alias(self):
        with patch("compiler_detection.shutil.which", side_effect=lambda name: r"C:\Tools\gcc.exe" if name == "gcc" else None), \
             patch("compiler_detection._run_command", side_effect=lambda argv, timeout=0: (
                 "clang version 18.1.0" if argv[-1] == "--version" else "x86_64-pc-windows-msvc"
             )), \
             patch("compiler_detection._discover_visual_studio_toolsets", return_value=[]):
            result = detect_compilers(platform_name="Windows")

        self.assertEqual(result["compilers"][0]["family"], "Clang-compatible GCC driver")

    def test_missing_compilers_are_explicit_and_never_probe_unresolved_names(self):
        run = unittest.mock.Mock(side_effect=AssertionError("must not execute"))
        with patch("compiler_detection.shutil.which", return_value=None), \
             patch("compiler_detection._run_command", run):
            result = detect_compilers(platform_name="Linux")

        self.assertEqual(result["compilers"], [])
        self.assertEqual(result["detected_count"], 0)
        run.assert_not_called()

    def test_tool_is_listed_as_read_only_and_returns_machine_readable_inventory(self):
        from analysis_policy import is_mutating_call
        from tools import READONLY_PARALLEL_TOOLS, TOOL_SCHEMAS, Workspace, run_tool, tool_catalog_entries

        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item.get("function", {}).get("name") == "compiler_detection_tool")
        self.assertEqual(schema["parameters"]["required"], [])
        self.assertIn("compiler_detection_tool", READONLY_PARALLEL_TOOLS)
        self.assertFalse(is_mutating_call("compiler_detection_tool", {}))
        catalog = {item["name"]: item for item in tool_catalog_entries()}
        self.assertEqual(catalog["compiler_detection_tool"]["group"], "projekt")

        with tempfile.TemporaryDirectory() as temp, \
             patch("compiler_detection.shutil.which", return_value=None), \
             patch("compiler_detection._discover_visual_studio_toolsets", return_value=[]):
            ok, raw = run_tool(Workspace(temp), "compiler_detection_tool", {})
        self.assertTrue(ok)
        self.assertEqual(json.loads(raw)["detected_count"], 0)


if __name__ == "__main__":
    unittest.main()
