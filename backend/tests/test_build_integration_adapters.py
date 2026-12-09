from __future__ import annotations

import sys
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import TOOL_SCHEMAS, Workspace, run_project_check
import agent


class BuildIntegrationAdapterTests(unittest.TestCase):
    def _project(self, filename: str) -> tuple[tempfile.TemporaryDirectory, Workspace, Path]:
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        (root / filename).write_text("", encoding="utf-8")
        return temp, Workspace(str(root)), root

    def _runner(self, returncode: int = 0, stdout: str = "build succeeded"):
        return patch("tools._run_subprocess_cancellable", return_value=SimpleNamespace(
            stdout=stdout, stderr="", returncode=returncode,
        ))

    def test_maven_uses_standard_lifecycle_for_build_and_test(self):
        temp, workspace, _ = self._project("pom.xml")
        self.addCleanup(temp.cleanup)
        for action, expected in (
            ("build", [r"C:\Tools\mvn.exe", "-B", "package"]),
            ("test", [r"C:\Tools\mvn.exe", "-B", "test"]),
        ):
            with self.subTest(action=action), \
                 patch("tools.shutil.which", side_effect=lambda name: r"C:\Tools\mvn.exe" if name == "mvn" else None), \
                 self._runner() as runner:
                ok, output = run_project_check(workspace, "maven", action)
            self.assertTrue(ok, output)
            self.assertEqual(runner.call_args.args[0], expected)

    def test_make_uses_only_standard_fixed_targets(self):
        temp, workspace, _ = self._project("Makefile")
        self.addCleanup(temp.cleanup)
        for action, expected in (("build", [r"C:\Tools\make.exe"]),
                                 ("test", [r"C:\Tools\make.exe", "test"])):
            with self.subTest(action=action), \
                 patch("tools.shutil.which", side_effect=lambda name: r"C:\Tools\make.exe" if name == "make" else None), \
                 self._runner() as runner:
                ok, output = run_project_check(workspace, "make", action)
            self.assertTrue(ok, output)
            self.assertEqual(runner.call_args.args[0], expected)

    def test_make_passes_profile_and_platform_as_explicit_build_variables(self):
        temp, workspace, _ = self._project("Makefile")
        self.addCleanup(temp.cleanup)
        with patch("tools.shutil.which", return_value=r"C:\Tools\make.exe"), \
             self._runner() as runner:
            ok, output = run_project_check(
                workspace, "make", "build", profile="debug",
                target="app", target_platform="x64",
            )

        self.assertTrue(ok, output)
        self.assertEqual(runner.call_args.args[0], [
            r"C:\Tools\make.exe", "INFLICTION_BUILD_PROFILE=debug",
            "INFLICTION_TARGET_PLATFORM=x64", "app",
        ])
        self.assertIn("INFLICTION_BUILD_PROFILE/INFLICTION_TARGET_PLATFORM", output)

    def test_swift_package_uses_swiftpm_build_and_test(self):
        temp, workspace, _ = self._project("Package.swift")
        self.addCleanup(temp.cleanup)
        for action, expected in (("build", [r"C:\Swift\swift.exe", "build"]),
                                 ("test", [r"C:\Swift\swift.exe", "test"])):
            with self.subTest(action=action), \
                 patch("tools.shutil.which", side_effect=lambda name: r"C:\Swift\swift.exe" if name == "swift" else None), \
                 self._runner() as runner:
                ok, output = run_project_check(workspace, "swift", action)
            self.assertTrue(ok, output)
            self.assertEqual(runner.call_args.args[0], expected)

    def test_cmake_configures_in_workspace_build_area_then_builds_and_tests(self):
        temp, workspace, root = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        executables = {"cmake": r"C:\Tools\cmake.exe", "ctest": r"C:\Tools\ctest.exe"}
        with patch("tools.shutil.which", side_effect=lambda name: executables.get(name)), \
             self._runner() as runner:
            ok, output = run_project_check(workspace, "cmake", "test")

        self.assertTrue(ok, output)
        build_dir = root / ".infliction-build" / "cmake"
        self.assertEqual([call.args[0] for call in runner.call_args_list], [
            [executables["cmake"], "-S", str(root), "-B", str(build_dir),
             "-DCMAKE_BUILD_TYPE=Release"],
            [executables["cmake"], "--build", str(build_dir), "--config", "Release"],
            [executables["ctest"], "--test-dir", str(build_dir), "--output-on-failure", "-C", "Release"],
        ])

    def test_cmake_build_provenance_records_configure_and_build_commands(self):
        temp, workspace, root = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        cmake = r"C:\Tools\cmake.exe"
        with patch("tools.shutil.which", side_effect=lambda name: cmake if name == "cmake" else None), \
             self._runner() as runner:
            ok, output = run_project_check(workspace, "cmake", "build")

        self.assertTrue(ok, output)
        summary = json.loads(next(
            line.partition(": ")[2] for line in output.splitlines()
            if line.startswith("BUILD_PROVENANCE: ")
        ))
        record = json.loads((root / summary["path"]).read_text(encoding="utf-8"))
        self.assertEqual(record["build"]["system"], "cmake")
        self.assertEqual(len(record["command"]), 2)
        self.assertEqual(record["command"][0][0], "cmake.exe")
        self.assertIn("--build", record["command"][1])
        self.assertEqual(len(runner.call_args_list), 2)

    def test_cmake_default_and_release_profiles_share_incremental_build_cache(self):
        temp, workspace, root = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        executables = {"cmake": r"C:\Tools\cmake.exe"}
        build_dirs = []

        def capture(command, **kwargs):
            if command[1] == "-S":
                build_dirs.append(command[4])
            elif command[1] == "--build":
                build_dirs.append(command[2])
            return SimpleNamespace(stdout="build succeeded", stderr="", returncode=0)

        with patch("tools.shutil.which", side_effect=lambda name: executables.get(name)), \
             patch("tools._run_subprocess_cancellable", side_effect=capture):
            default_ok, default_output = run_project_check(workspace, "cmake", "build")
            release_ok, release_output = run_project_check(
                workspace, "cmake", "build", profile="release",
            )

        self.assertTrue(default_ok, default_output)
        self.assertTrue(release_ok, release_output)
        self.assertEqual(build_dirs[0], build_dirs[2])
        self.assertEqual(build_dirs[1], build_dirs[3])
        self.assertEqual(build_dirs[0], str(root / ".infliction-build" / "cmake"))

    def test_native_build_reports_incremental_mode_without_cleaning(self):
        temp, workspace, _ = self._project("pom.xml")
        self.addCleanup(temp.cleanup)
        with patch("tools.shutil.which", return_value=r"C:\Tools\mvn.exe"), \
             self._runner(stdout="Nothing to compile - all classes are up to date") as runner:
            ok, output = run_project_check(workspace, "maven", "build")

        self.assertTrue(ok, output)
        self.assertNotIn("clean", " ".join(runner.call_args.args[0]).casefold())
        status_line = next(line for line in output.splitlines()
                           if line.startswith("INCREMENTAL_BUILD: "))
        status = json.loads(status_line.partition(": ")[2])
        self.assertEqual(status["mode"], "manager_native")
        self.assertEqual(status["status"], "reuse_reported")
        self.assertFalse(status["clean_performed"])

    def test_custom_npm_build_does_not_claim_incremental_behavior(self):
        temp, workspace, root = self._project("package.json")
        self.addCleanup(temp.cleanup)
        (root / "package.json").write_text(
            '{"scripts":{"build":"node build.js"}}', encoding="utf-8",
        )
        with patch("tools.shutil.which", return_value=r"C:\Tools\npm.cmd"), \
             self._runner(stdout="build finished") as runner:
            ok, output = run_project_check(workspace, "npm", "build")

        self.assertTrue(ok, output)
        status_line = next(line for line in output.splitlines()
                           if line.startswith("INCREMENTAL_BUILD: "))
        status = json.loads(status_line.partition(": ")[2])
        self.assertEqual(status["mode"], "custom_script")
        self.assertEqual(status["status"], "unknown")

    def test_npm_profiled_test_runs_the_selected_package_script(self):
        temp, workspace, root = self._project("package.json")
        self.addCleanup(temp.cleanup)
        (root / "package.json").write_text(
            '{"scripts":{"test":"node test.js","test:debug":"node debug-test.js"}}',
            encoding="utf-8",
        )
        with patch("tools.shutil.which", return_value=r"C:\Tools\npm.exe"), \
             self._runner() as runner:
            ok, output = run_project_check(
                workspace, "npm", "test", profile="debug",
                build_flags=["--test-reporter=spec"],
            )

        self.assertTrue(ok, output)
        self.assertEqual(runner.call_args.args[0], [
            r"C:\Tools\npm.exe", "run", "test:debug", "--", "--test-reporter=spec",
        ])

    def test_npm_build_passes_target_platform_to_script_and_provenance(self):
        temp, workspace, root = self._project("package.json")
        self.addCleanup(temp.cleanup)
        (root / "package.json").write_text(
            '{"scripts":{"build:release":"node build.js"}}', encoding="utf-8",
        )
        with patch("tools.shutil.which", return_value=r"C:\Tools\npm.exe"), \
             self._runner() as runner:
            ok, output = run_project_check(
                workspace, "npm", "build", profile="release", target="desktop",
                target_platform="win-x64",
            )

        self.assertTrue(ok, output)
        self.assertEqual(runner.call_args.args[0], [
            r"C:\Tools\npm.exe", "--workspace", "desktop", "run", "build:release",
        ])
        self.assertEqual(runner.call_args.kwargs["env"]["INFLICTION_TARGET_PLATFORM"], "win-x64")
        self.assertIn("INFLICTION_TARGET_PLATFORM", output)
        provenance_summary = json.loads(next(
            line.partition(": ")[2] for line in output.splitlines()
            if line.startswith("BUILD_PROVENANCE: ")
        ))
        provenance = json.loads((root / provenance_summary["path"]).read_text(encoding="utf-8"))
        self.assertEqual(provenance["environment"]["INFLICTION_TARGET_PLATFORM"], "win-x64")

    def test_cmake_uses_selected_build_profile_target_platform_and_flags(self):
        temp, workspace, root = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        executables = {"cmake": r"C:\Tools\cmake.exe", "ctest": r"C:\Tools\ctest.exe"}
        calls = []

        def capture(command, **kwargs):
            calls.append((list(command), kwargs))
            return SimpleNamespace(stdout="build succeeded", stderr="", returncode=0)

        with patch("tools.shutil.which", side_effect=lambda name: executables.get(name)), \
             patch("tools._run_subprocess_cancellable", side_effect=capture):
            ok, output = run_project_check(
                workspace, "cmake", "test", profile="debug", target="app",
                target_platform="x64", build_flags=["-j4"],
            )

        self.assertTrue(ok, output)
        build_dir = Path(calls[0][0][4])
        self.assertEqual(build_dir.parent, root / ".infliction-build" / "cmake")
        self.assertTrue(build_dir.name.startswith("debug-x64-"))
        self.assertEqual(calls[0][0][0:4], [executables["cmake"], "-S", str(root), "-B"])
        self.assertEqual(calls[0][0][5:], ["-DCMAKE_BUILD_TYPE=Debug", "-A", "x64"])
        self.assertEqual(calls[1][0], [executables["cmake"], "--build", str(build_dir), "--config", "Debug", "--target", "app", "--", "-j4"])
        self.assertEqual(calls[2][0][-2:], ["-C", "Debug"])

    def test_cmake_toolchain_file_is_applied_and_content_changes_get_separate_cache(self):
        temp, workspace, root = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        toolchain = root / "cmake" / "windows-toolchain.cmake"
        toolchain.parent.mkdir()
        toolchain.write_text("set(CMAKE_SYSTEM_NAME Windows)\n", encoding="utf-8")
        calls = []

        def capture(command, **kwargs):
            calls.append(list(command))
            return SimpleNamespace(stdout="build succeeded", stderr="", returncode=0)

        with patch("tools.shutil.which", return_value=r"C:\Tools\cmake.exe"), \
             patch("tools._run_subprocess_cancellable", side_effect=capture):
            first_ok, first_output = run_project_check(
                workspace, "cmake", "build", toolchain_file="cmake/windows-toolchain.cmake",
            )
            toolchain.write_text(
                "set(CMAKE_SYSTEM_NAME Windows)\nset(CMAKE_SYSTEM_PROCESSOR AMD64)\n",
                encoding="utf-8",
            )
            second_ok, second_output = run_project_check(
                workspace, "cmake", "build", toolchain_file="cmake/windows-toolchain.cmake",
            )

        self.assertTrue(first_ok, first_output)
        self.assertTrue(second_ok, second_output)
        configure_calls = [command for command in calls if command[1] == "-S"]
        self.assertEqual(len(configure_calls), 2)
        self.assertEqual(
            f"-DCMAKE_TOOLCHAIN_FILE={toolchain.resolve()}",
            next(arg for arg in configure_calls[0] if arg.startswith("-DCMAKE_TOOLCHAIN_FILE=")),
        )
        self.assertEqual(
            f"-DCMAKE_TOOLCHAIN_FILE={toolchain.resolve()}",
            next(arg for arg in configure_calls[1] if arg.startswith("-DCMAKE_TOOLCHAIN_FILE=")),
        )
        self.assertNotEqual(configure_calls[0][4], configure_calls[1][4])

    def test_cmake_platform_cache_keys_do_not_collide_after_path_sanitizing(self):
        temp, workspace, _ = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        calls = []

        def capture(command, **kwargs):
            calls.append(list(command))
            return SimpleNamespace(stdout="build succeeded", stderr="", returncode=0)

        with patch("tools.shutil.which", return_value=r"C:\Tools\cmake.exe"), \
             patch("tools._run_subprocess_cancellable", side_effect=capture):
            first_ok, first_output = run_project_check(
                workspace, "cmake", "build", target_platform="arm64/v8a",
            )
            second_ok, second_output = run_project_check(
                workspace, "cmake", "build", target_platform="arm64-v8a",
            )

        self.assertTrue(first_ok, first_output)
        self.assertTrue(second_ok, second_output)
        configure_calls = [command for command in calls if command[1] == "-S"]
        self.assertNotEqual(configure_calls[0][4], configure_calls[1][4])

    def test_cmake_toolchain_change_during_configure_stops_before_build(self):
        temp, workspace, root = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        toolchain = root / "toolchain.cmake"
        toolchain.write_text("set(CMAKE_SYSTEM_NAME Generic)\n", encoding="utf-8")
        calls = []

        def capture(command, **kwargs):
            calls.append(list(command))
            if command[1] == "-S":
                toolchain.write_text(
                    "set(CMAKE_SYSTEM_NAME Generic)\nset(CMAKE_SYSTEM_PROCESSOR x86_64)\n",
                    encoding="utf-8",
                )
            return SimpleNamespace(stdout="build succeeded", stderr="", returncode=0)

        with patch("tools.shutil.which", return_value=r"C:\Tools\cmake.exe"), \
             patch("tools._run_subprocess_cancellable", side_effect=capture):
            ok, output = run_project_check(
                workspace, "cmake", "build", toolchain_file="toolchain.cmake",
            )

        self.assertFalse(ok)
        self.assertIn("Toolchain-Datei wurde waehrend der Konfiguration", output)
        self.assertEqual(len(calls), 1)

    def test_toolchain_file_is_cmake_only_and_cannot_escape_workspace(self):
        temp, workspace, root = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        outside_file = Path(outside.name) / "toolchain.cmake"
        outside_file.write_text("set(CMAKE_SYSTEM_NAME Generic)\n", encoding="utf-8")
        with patch("tools.shutil.which") as which:
            ok, output = run_project_check(
                workspace, "cmake", "build", toolchain_file=str(outside_file),
            )
        self.assertFalse(ok)
        self.assertIn("ausserhalb des Projektordners", output)
        which.assert_not_called()

        (root / "toolchain.cmake").write_text(
            "set(CMAKE_SYSTEM_NAME Generic)\n", encoding="utf-8",
        )
        with patch("tools.shutil.which") as which:
            ok, output = run_project_check(
                workspace, "python", "test", toolchain_file="toolchain.cmake",
            )
        self.assertFalse(ok)
        self.assertIn("nur für CMake", output)
        which.assert_not_called()

    def test_cargo_build_maps_profile_package_platform_and_extra_flags(self):
        temp, workspace, _ = self._project("Cargo.toml")
        self.addCleanup(temp.cleanup)
        with patch("tools.shutil.which", return_value=r"C:\Tools\cargo.exe"), \
             self._runner() as runner:
            ok, output = run_project_check(
                workspace, "cargo", "build", profile="release", target="app",
                target_platform="x86_64-pc-windows-msvc", build_flags=["--features", "gui"],
            )
        self.assertTrue(ok, output)
        self.assertEqual(runner.call_args.args[0], [
            r"C:\Tools\cargo.exe", "build", "--release", "--package", "app",
            "--target", "x86_64-pc-windows-msvc", "--features", "gui",
        ])

    def test_go_build_maps_cross_platform_environment_and_debug_flags(self):
        temp, workspace, _ = self._project("go.mod")
        self.addCleanup(temp.cleanup)
        calls = []

        def capture(command, **kwargs):
            calls.append((list(command), kwargs))
            return SimpleNamespace(stdout="build succeeded", stderr="", returncode=0)

        with patch("tools.shutil.which", return_value=r"C:\Tools\go.exe"), \
             patch("tools._run_subprocess_cancellable", side_effect=capture):
            ok, output = run_project_check(
                workspace, "go", "build", profile="debug", target="./cmd/app",
                target_platform="windows/amd64",
            )
        self.assertTrue(ok, output)
        self.assertEqual(calls[0][0], [r"C:\Tools\go.exe", "build", "-gcflags=all=-N -l", "./cmd/app"])
        self.assertEqual(calls[0][1]["env"]["GOOS"], "windows")
        self.assertEqual(calls[0][1]["env"]["GOARCH"], "amd64")

    def test_dotnet_build_maps_configuration_framework_runtime_and_flags(self):
        temp, workspace, root = self._project("app.csproj")
        self.addCleanup(temp.cleanup)
        with patch("tools.shutil.which", return_value=r"C:\Tools\dotnet.exe"), \
             self._runner() as runner:
            ok, output = run_project_check(
                workspace, "dotnet", "build", profile="release", target="net8.0",
                target_platform="win-x64", build_flags=["--no-restore"],
            )
        self.assertTrue(ok, output)
        self.assertEqual(runner.call_args.args[0], [
            r"C:\Tools\dotnet.exe", "build", str(root / "app.csproj"),
            "--configuration", "Release", "--framework", "net8.0", "--runtime", "win-x64",
            "--no-restore",
        ])

    def test_run_project_check_schema_exposes_build_configuration_fields(self):
        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item.get("function", {}).get("name") == "run_project_check")
        properties = schema["parameters"]["properties"]
        self.assertIn("profile", properties)
        self.assertIn("target", properties)
        self.assertIn("target_platform", properties)
        self.assertIn("toolchain_file", properties)
        self.assertIn("build_flags", properties)
        self.assertIn(
            "INFLICTION_TARGET_PLATFORM", properties["target_platform"]["description"],
        )
        self.assertIn("INCREMENTAL_BUILD", schema["description"])
        self.assertIn("BUILD_PROVENANCE", schema["description"])

    def test_successful_build_reports_artifacts_from_manager_output_directories(self):
        temp, workspace, root = self._project("pom.xml")
        self.addCleanup(temp.cleanup)
        output_dir = root / "target"
        output_dir.mkdir()
        (output_dir / "app.jar").write_bytes(b"jar-output")
        classes = output_dir / "classes"
        classes.mkdir()
        (classes / "App.class").write_bytes(b"class-output")
        with patch("tools.shutil.which", return_value=r"C:\Tools\mvn.exe"), \
             self._runner() as runner:
            ok, output = run_project_check(workspace, "maven", "build")

        self.assertTrue(ok, output)
        self.assertIn("BUILD_ARTIFACTS: ", output)
        inventory_line = next(line for line in output.splitlines()
                              if line.startswith("BUILD_ARTIFACTS: "))
        inventory = json.loads(inventory_line.partition(": ")[2])
        self.assertEqual(inventory["artifact_count"], 2)
        self.assertEqual(
            {item["path"] for item in inventory["artifacts"]},
            {"target/app.jar", "target/classes/App.class"},
        )
        self.assertEqual(inventory["status"], "complete")
        summary_line = next(line for line in output.splitlines()
                            if line.startswith("BUILD_ARTIFACTS_SUMMARY: "))
        summary = json.loads(summary_line.partition(": ")[2])
        self.assertEqual(summary["artifact_count"], 2)
        self.assertEqual(summary["sample_paths"], ["target/app.jar", "target/classes/App.class"])

    def test_build_writes_reproducibility_record_with_hashed_inputs_and_redacted_command(self):
        temp, workspace, root = self._project("pom.xml")
        self.addCleanup(temp.cleanup)
        (root / "src").mkdir()
        (root / "src" / "Main.java").write_text("class Main {}\n", encoding="utf-8")
        with patch("tools.shutil.which", return_value=r"C:\Tools\mvn.exe"), \
             patch("tools._probe_build_tool_version", return_value={
                 "status": "ok", "version": "Apache Maven 3.9.9",
             }, create=True), \
             self._runner() as runner:
            ok, output = run_project_check(
                workspace, "maven", "build", build_flags=["-Dtoken=secret-value"],
            )

        self.assertTrue(ok, output)
        record_line = next(line for line in output.splitlines()
                           if line.startswith("BUILD_PROVENANCE: "))
        summary = json.loads(record_line.partition(": ")[2])
        record_path = root / summary["path"]
        record = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertEqual(record["tool"]["version"], "Apache Maven 3.9.9")
        self.assertEqual(record["status"], "complete")
        self.assertEqual({item["path"] for item in record["input_snapshot"]["files"]}, {
            "pom.xml", "src/Main.java",
        })
        self.assertTrue(all(
            len(item["sha256"]) == 64
            for item in record["input_snapshot"]["files"]
        ))
        self.assertNotIn("secret-value", json.dumps(record))
        self.assertIn("<redacted>", json.dumps(record["command"]))
        self.assertTrue(record["command_redacted"])
        self.assertEqual(runner.call_args.args[0][-2:], ["-Dtoken=secret-value", "package"])
        self.assertNotIn("secret-value", output)

    def test_build_provenance_marks_inputs_changed_during_build(self):
        temp, workspace, root = self._project("pom.xml")
        self.addCleanup(temp.cleanup)

        def mutate_input(*_args, **_kwargs):
            (root / "pom.xml").write_text("changed during build", encoding="utf-8")
            return SimpleNamespace(stdout="build succeeded", stderr="", returncode=0)

        with patch("tools.shutil.which", return_value=r"C:\Tools\mvn.exe"), \
             patch("tools._probe_build_tool_version", return_value={
                 "status": "ok", "version": "Apache Maven 3.9.9",
             }, create=True), \
             patch("tools._run_subprocess_cancellable", side_effect=mutate_input):
            ok, output = run_project_check(workspace, "maven", "build")

        self.assertTrue(ok, output)
        summary = json.loads(next(
            line.partition(": ")[2] for line in output.splitlines()
            if line.startswith("BUILD_PROVENANCE: ")
        ))
        record = json.loads((root / summary["path"]).read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "inputs_changed_during_build")
        self.assertEqual(record["input_snapshot"]["input_mutations"], ["pom.xml"])

    def test_artifact_inventory_skips_dependency_and_vcs_trees(self):
        temp, workspace, root = self._project("package.json")
        self.addCleanup(temp.cleanup)
        (root / "package.json").write_text(
            '{"scripts":{"build":"node build.js"}}', encoding="utf-8",
        )
        dist = root / "dist"
        dist.mkdir()
        (dist / "app.js").write_text("built", encoding="utf-8")
        dependencies = root / "node_modules" / "pkg" / "dist"
        dependencies.mkdir(parents=True)
        (dependencies / "dependency.dll").write_bytes(b"not-project-output")
        git = root / ".git" / "dist"
        git.mkdir(parents=True)
        (git / "history.exe").write_bytes(b"not-project-output")
        with patch("tools.shutil.which", return_value=r"C:\Tools\npm.cmd"), \
             self._runner() as runner:
            ok, output = run_project_check(workspace, "npm", "build")

        self.assertTrue(ok, output)
        inventory_line = next(line for line in output.splitlines()
                              if line.startswith("BUILD_ARTIFACTS: "))
        inventory = json.loads(inventory_line.partition(": ")[2])
        self.assertEqual(
            {item["path"] for item in inventory["artifacts"]},
            {"dist/app.js"},
        )

    def test_artifact_inventory_does_not_count_cmake_metadata_as_a_binary(self):
        temp, workspace, root = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        build_dir = root / ".infliction-build" / "cmake"
        build_dir.mkdir(parents=True)
        (build_dir / "CMakeCache.txt").write_text("cache", encoding="utf-8")
        executables = {"cmake": r"C:\Tools\cmake.exe"}
        with patch("tools.shutil.which", side_effect=lambda name: executables.get(name)), \
             self._runner() as runner:
            ok, output = run_project_check(workspace, "cmake", "build")

        self.assertTrue(ok, output)
        inventory_line = next(line for line in output.splitlines()
                              if line.startswith("BUILD_ARTIFACTS: "))
        inventory = json.loads(inventory_line.partition(": ")[2])
        self.assertEqual(inventory["artifact_count"], 0)
        self.assertIn("recognized manager output directories", inventory["scope"])

    def test_go_build_inventory_finds_root_level_executable(self):
        temp, workspace, root = self._project("go.mod")
        self.addCleanup(temp.cleanup)
        (root / "app.exe").write_bytes(b"MZ-built-output")
        with patch("tools.shutil.which", return_value=r"C:\Tools\go.exe"), \
             self._runner() as runner:
            ok, output = run_project_check(workspace, "go", "build")

        self.assertTrue(ok, output)
        inventory_line = next(line for line in output.splitlines()
                              if line.startswith("BUILD_ARTIFACTS: "))
        inventory = json.loads(inventory_line.partition(": ")[2])
        self.assertEqual(inventory["artifacts"][0]["path"], "app.exe")
        self.assertEqual(inventory["artifacts"][0]["kind"], "binary")

    def test_cmake_test_does_not_report_success_when_no_tests_exist(self):
        temp, workspace, _ = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        executables = {"cmake": r"C:\Tools\cmake.exe", "ctest": r"C:\Tools\ctest.exe"}
        run = patch("tools._run_subprocess_cancellable", side_effect=[
            SimpleNamespace(stdout="configure ok", stderr="", returncode=0),
            SimpleNamespace(stdout="build ok", stderr="", returncode=0),
            SimpleNamespace(stdout="No tests were found!!!", stderr="", returncode=0),
        ])
        with patch("tools.shutil.which", side_effect=lambda name: executables.get(name)), run:
            ok, output = run_project_check(workspace, "cmake", "test")

        self.assertFalse(ok)
        self.assertIn("NO TESTS FOUND", output)

    def test_each_adapter_requires_its_own_project_manifest(self):
        temp, workspace, _ = self._project("README.md")
        self.addCleanup(temp.cleanup)
        for system in ("cmake", "make", "maven", "swift"):
            with self.subTest(system=system):
                ok, output = run_project_check(workspace, system, "build")
                self.assertFalse(ok)
                self.assertIn("fehlt", output.casefold())

    def test_cmake_stops_after_configuration_failure(self):
        temp, workspace, _ = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        executables = {"cmake": r"C:\Tools\cmake.exe", "ctest": r"C:\Tools\ctest.exe"}
        run = patch("tools._run_subprocess_cancellable", return_value=SimpleNamespace(
            stdout="CMake Error", stderr="missing compiler", returncode=1,
        ))
        with patch("tools.shutil.which", side_effect=lambda name: executables.get(name)), run as runner:
            ok, output = run_project_check(workspace, "cmake", "test")

        self.assertFalse(ok)
        self.assertIn("cmake configure (Exit 1)", output)
        self.assertIn("RUNTIME_FAILURE_CONTEXT: ", output)
        failure_context = json.loads(output.split("RUNTIME_FAILURE_CONTEXT: ", 1)[1])
        self.assertEqual(failure_context["runner"]["system"], "cmake")
        self.assertEqual(failure_context["inputs"]["path"], ".")
        self.assertEqual(runner.call_count, 1)

    def test_cmake_rejects_a_cache_configured_for_another_source_tree(self):
        temp, workspace, root = self._project("CMakeLists.txt")
        self.addCleanup(temp.cleanup)
        build_dir = root / ".infliction-build" / "cmake"
        build_dir.mkdir(parents=True)
        (build_dir / "CMakeCache.txt").write_text(
            "CMAKE_HOME_DIRECTORY:INTERNAL=C:/other/source\n", encoding="utf-8",
        )
        with patch("tools.shutil.which", return_value=r"C:\Tools\cmake.exe"), \
             patch("tools._run_subprocess_cancellable") as runner:
            ok, output = run_project_check(workspace, "cmake", "build")

        self.assertFalse(ok)
        self.assertIn("anderen Quellordner", output)
        runner.assert_not_called()

    def test_maven_prefers_project_wrapper(self):
        temp, workspace, root = self._project("pom.xml")
        self.addCleanup(temp.cleanup)
        wrapper = root / "mvnw.cmd"
        wrapper.write_text("@echo off\n", encoding="utf-8")
        with patch("tools.shutil.which", return_value=None), self._runner() as runner:
            ok, output = run_project_check(workspace, "maven", "build")

        self.assertTrue(ok, output)
        command = runner.call_args.args[0]
        self.assertEqual(command[-3:], [str(wrapper), "-B", "package"])

    def test_agent_selects_adapters_from_task_or_workspace_manifest(self):
        cases = (
            ("Build this with CMake", "cmake"),
            ("Run the Maven tests", "maven"),
            ("Build the Swift package", "swift"),
            ("Run Makefile tests", "make"),
        )
        for task, expected in cases:
            with self.subTest(task=task):
                self.assertEqual(agent._project_check_system(task), expected)
                self.assertTrue(agent._requires_project_check(task))

        for manifest, expected in (("CMakeLists.txt", "cmake"), ("pom.xml", "maven"),
                                   ("Package.swift", "swift"), ("Makefile", "make")):
            temp, workspace, _ = self._project(manifest)
            self.addCleanup(temp.cleanup)
            self.assertEqual(agent._workspace_project_check_system(workspace), expected)
            self.assertTrue(agent._requires_project_check("Build the project", workspace))
            self.assertEqual(agent._project_check_system("Build the project", workspace), expected)


if __name__ == "__main__":
    unittest.main()
