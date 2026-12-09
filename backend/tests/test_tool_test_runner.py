import tempfile
import unittest
import json
from pathlib import Path
import sys
import os
import subprocess
import shutil
import warnings
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_exe import HIDDEN
from tools import (
    TOOL_SCHEMAS, ToolError, Workspace, _unittest_run_override_diagnostics, build_exe,
    extract_test_result_metrics, run_tests, run_tool, validate_edited_file, verify_exe,
)


class RunTestsToolTests(unittest.TestCase):
    def test_test_result_metrics_parse_unittest_pass_fail_and_skip_counts(self):
        passed = extract_test_result_metrics(
            "TESTS BESTANDEN\nRan 5 tests in 0.1s\n\nOK (skipped=2)"
        )
        failed = extract_test_result_metrics(
            "TESTS FEHLGESCHLAGEN (Exit 1)\nRan 7 tests in 0.1s\n"
            "FAILED (failures=2, errors=1, skipped=1)"
        )

        self.assertEqual(passed, {
            "test_total": 5, "test_passed": 3, "test_failed": 0,
            "test_skipped": 2, "test_summary_format": "unittest",
        })
        self.assertEqual(failed, {
            "test_total": 7, "test_passed": 3, "test_failed": 3,
            "test_skipped": 1, "test_summary_format": "unittest",
        })

    def test_test_result_metrics_parse_tap_and_leave_unknown_summaries_unclaimed(self):
        tap = extract_test_result_metrics(
            "ℹ tests 8\nℹ pass 5\nℹ fail 1\nℹ cancelled 0\nℹ skipped 2\nℹ todo 0"
        )

        self.assertEqual(tap, {
            "test_total": 8, "test_passed": 5, "test_failed": 1,
            "test_skipped": 2, "test_summary_format": "node_tap",
            "test_cancelled": 0, "test_todo": 0,
        })
        self.assertEqual(extract_test_result_metrics("Build completed"), {})

    def test_test_result_metrics_parse_pytest_outcomes(self):
        metrics = extract_test_result_metrics(
            "================ 2 failed, 5 passed, 1 skipped, 1 xfailed, "
            "1 xpassed, 3 deselected in 1.25s ================"
        )

        self.assertEqual(metrics, {
            "test_total": 10, "test_passed": 6, "test_failed": 2,
            "test_skipped": 2, "test_summary_format": "pytest",
        })

    def test_test_result_metrics_parse_pytest_quiet_summary_and_errors(self):
        metrics = extract_test_result_metrics(
            "1 error, 2 passed, 1 skipped in 0.42s (0:00:00)"
        )

        self.assertEqual(metrics, {
            "test_total": 4, "test_passed": 2, "test_failed": 1,
            "test_skipped": 1, "test_summary_format": "pytest",
        })

    def test_test_result_metrics_parse_jest_counts_without_counting_suites(self):
        metrics = extract_test_result_metrics(
            "Test Suites: 2 passed, 2 total\n"
            "Tests:       1 failed, 3 passed, 1 skipped, 1 todo, 6 total\n"
            "Snapshots:   0 total\nTime:        0.82 s"
        )

        self.assertEqual(metrics, {
            "test_total": 6, "test_passed": 3, "test_failed": 1,
            "test_skipped": 1, "test_todo": 1,
            "test_summary_format": "jest",
        })

    def test_test_result_metrics_parse_vitest_summary(self):
        metrics = extract_test_result_metrics(
            " Test Files  2 passed (2)\n Tests  5 passed | 1 skipped (6)\n"
            " Duration  812ms"
        )

        self.assertEqual(metrics, {
            "test_total": 6, "test_passed": 5, "test_failed": 0,
            "test_skipped": 1, "test_summary_format": "vitest",
        })

    def test_explicit_node_test_file_is_routed_to_node_runner(self):
        with tempfile.TemporaryDirectory() as temp:
            test_file = Path(temp) / "tests" / "app.test.cjs"
            test_file.parent.mkdir()
            test_file.write_text("", encoding="utf-8")
            with patch("tools.run_project_check", return_value=(True, "node ok")) as check:
                ok, output = run_tests(Workspace(temp), "tests/app.test.cjs")

        self.assertTrue(ok, output)
        self.assertEqual(output, "node ok")
        self.assertEqual(check.call_args.args[1:3], ("node", "test"))
        self.assertEqual(check.call_args.args[3], "tests/app.test.cjs")

    def test_run_tests_allows_slow_full_suites_to_finish(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_sample.py").write_text(
                "import unittest\nclass TestSample(unittest.TestCase):\n"
                " def test_pass(self): self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )
            completed = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="Ran 1 test in 0.1s\nOK", stderr="",
            )
            with patch("tools.subprocess.run", return_value=completed) as run:
                ok, output = run_tests(Workspace(temp))

        self.assertTrue(ok, output)
        self.assertEqual(run.call_args.kwargs["timeout"], 180)

    def test_empty_package_path_falls_back_to_workspace_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sentineldesk").mkdir()
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            (tests / "test_sample.py").write_text(
                "import unittest\nclass TestSample(unittest.TestCase):\n"
                " def test_pass(self): self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )

            ok, output = run_tests(Workspace(temp), "sentineldesk")

        self.assertTrue(ok, output)
        self.assertIn("sentineldesk enthaelt keine Tests; pruefe stattdessen tests", output)
        self.assertIn("Ran 1 test", output)

    def test_large_failure_output_keeps_initial_diagnostic_and_final_summary(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_sample.py").write_text(
                "import unittest\nclass TestSample(unittest.TestCase):\n"
                " def test_fail(self): self.fail('not run')\n",
                encoding="utf-8",
            )
            output = "ROOT_CAUSE: first assertion failed\n" + ("x" * 9000) + "\nFAILED (failures=1)"
            completed = subprocess.CompletedProcess(
                args=[], returncode=1, stdout=output, stderr="",
            )
            with patch("tools.subprocess.run", return_value=completed):
                ok, result = run_tests(Workspace(temp))

        self.assertFalse(ok)
        self.assertIn("ROOT_CAUSE: first assertion failed", result)
        self.assertIn("FAILED (failures=1)", result)
        self.assertIn("truncated", result.casefold())

    def test_descendant_pid_discovery_includes_nested_pyinstaller_workers(self):
        from tools import _descendant_process_ids

        descendants = _descendant_process_ids(100, [
            (101, 100), (102, 101), (200, 201), (201, 200), (103, 999),
        ])

        self.assertEqual(descendants, {100, 101, 102})

    def test_repeated_run_does_not_reuse_stale_bytecode_after_same_size_source_change(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            (tests / "test_app.py").write_text(
                "import unittest\nfrom app import VALUE\n"
                "class TestApp(unittest.TestCase):\n"
                " def test_value(self): self.assertEqual(VALUE, 1)\n",
                encoding="utf-8",
            )
            ws = Workspace(temp)
            first_ok, first_output = run_tests(ws, "tests")
            (root / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
            second_ok, second_output = run_tests(ws, "tests")

        self.assertTrue(first_ok, first_output)
        self.assertFalse(second_ok, "Changed source was hidden by cached bytecode.")
        self.assertIn("AssertionError: 2 != 1", second_output)

    def test_tests_directory_can_import_project_module(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "calc.py").write_text("def double(n): return n * 2\n", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            (tests / "test_calc.py").write_text(
                "import unittest\nfrom calc import double\n"
                "class T(unittest.TestCase):\n def test_double(self): self.assertEqual(double(4), 8)\n",
                encoding="utf-8",
            )

            ok, output = run_tests(Workspace(temp), "tests")

        self.assertTrue(ok, output)
        self.assertIn("Ran 1 test", output)


    def test_safe_recursive_scan_skips_external_junctions(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            external = Path(outside)
            (external / "private.py").write_text("EXTERNAL_PRIVATE_MARKER", encoding="utf-8")
            alias = Path(temp) / "linked-directory"
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(alias), str(external)],
                    capture_output=True, text=True, check=False,
                    encoding="utf-8", errors="replace",
                )
                if result.returncode:
                    self.skipTest(f"Could not create test junction: {result.stderr or result.stdout}")
            else:
                try:
                    alias.symlink_to(external, target_is_directory=True)
                except OSError as error:
                    self.skipTest(f"Could not create test symlink: {error}")
            ws = Workspace(temp)
            self.assertEqual(list(ws.rglob("*.py")), [])
            self.assertIn("Keine Treffer", ws.grep("EXTERNAL_PRIVATE_MARKER"))

    def test_grep_excludes_internal_run_history_unless_explicitly_requested(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            internal = root / ".infliction"
            internal.mkdir()
            (internal / "run-history.md").write_text(
                "old model claim: STALE_RUN_NOTE_MARKER", encoding="utf-8"
            )
            (root / "app.py").write_text(
                "current source has no stale note", encoding="utf-8"
            )
            ws = Workspace(root)

            self.assertIn("Keine Treffer", ws.grep("STALE_RUN_NOTE_MARKER"))
            explicit = ws.grep("STALE_RUN_NOTE_MARKER", include_internal=True)
            self.assertIn("run-history.md", explicit)
            self.assertIn("STALE_RUN_NOTE_MARKER", explicit)

    def test_grep_orders_paths_and_lines_deterministically(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "z_dir").mkdir()
            (root / "a_dir").mkdir()
            (root / "z_dir" / "z.py").write_text(
                "MATCH later\nMATCH last\n", encoding="utf-8",
            )
            (root / "a_dir" / "z.py").write_text("MATCH middle\n", encoding="utf-8")
            (root / "a.py").write_text("MATCH first\n", encoding="utf-8")
            (root / "z.py").write_text("MATCH root-last\n", encoding="utf-8")
            def unsorted_walk(_root, followlinks=False):
                directories = ["z_dir", "a_dir"]
                yield str(root), directories, ["z.py", "a.py"]
                for name in directories:
                    yield str(root / name), [], ["z.py"]

            with patch("tools.os.walk", side_effect=unsorted_walk):
                result = Workspace(root).grep("MATCH", max_hits=3)

        entries = result.splitlines()[1:4]
        self.assertEqual(entries, [
            "a.py:1: MATCH first",
            "z.py:1: MATCH root-last",
            "a_dir/z.py:1: MATCH middle",
        ])

    def test_grep_rejects_nonpositive_hit_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ToolError, "max_hits"):
                Workspace(temp).grep("MATCH", max_hits=0)

    def test_grep_literal_mode_matches_metacharacters_and_optional_case(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "literal.txt").write_text(
                "Value.*Name\nvalue.*name\nValueZZName\n", encoding="utf-8",
            )

            sensitive = Workspace(root).grep(
                "Value.*Name", mode="literal", case_sensitive=True,
            )
            insensitive = Workspace(root).grep(
                "Value.*Name", mode="literal", case_sensitive=False,
            )
            absent = Workspace(root).grep("Missing.*Value", mode="literal")

        self.assertIn("literal.txt:1: Value.*Name", sensitive)
        self.assertNotIn("literal.txt:2", sensitive)
        self.assertNotIn("literal.txt:3", sensitive)
        self.assertIn("2 Treffer:", insensitive)
        self.assertIn("literal.txt:2: value.*name", insensitive)
        self.assertNotIn("literal.txt:3", insensitive)
        self.assertIn("'Missing.*Value'", absent)
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ToolError, "mode"):
                Workspace(temp).grep("x", mode="approximate")
            with self.assertRaisesRegex(ToolError, "case_sensitive"):
                Workspace(temp).grep("x", case_sensitive=1)

    def test_grep_ripgrep_engine_uses_gitignore_line_numbers_and_bounded_pages(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
            (root / "sample.txt").write_text(
                "MATCH first\nMATCH second\n", encoding="utf-8",
            )
            (root / "visible.txt").write_text("MATCH third\n", encoding="utf-8")
            (root / "ignored.txt").write_text("MATCH ignored\n", encoding="utf-8")

            first = Workspace(root).grep(
                "MATCH", engine="ripgrep", max_hits=1, offset=0,
            )
            second = Workspace(root).grep(
                "MATCH", engine="ripgrep", max_hits=1, offset=1,
            )
            third = Workspace(root).grep(
                "MATCH", engine="ripgrep", max_hits=1, offset=2,
            )

        self.assertIn("sample.txt:1: MATCH first", first)
        self.assertIn("more=true", first)
        self.assertIn("scan_complete=false", first)
        self.assertIn("sample.txt:2: MATCH second", second)
        self.assertIn("visible.txt:1: MATCH third", third)
        self.assertIn("scan_complete=true", third)
        for result in (first, second, third):
            self.assertIn("engine=ripgrep", result)
            self.assertNotIn("ignored.txt:", result)

    def test_grep_ripgrep_rejects_options_it_cannot_honor(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ToolError, "context_lines"):
                Workspace(temp).grep("MATCH", engine="ripgrep", context_lines=1)
            with self.assertRaisesRegex(ToolError, "engine"):
                Workspace(temp).grep("MATCH", engine="unknown")

    def test_grep_ripgrep_reports_regex_engine_syntax_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "sample.txt").write_text("ab\n", encoding="utf-8")

            result = Workspace(temp).grep(r"(?<=a)b", engine="ripgrep")

        self.assertIn("scan_complete=false", result)
        self.assertIn("engine='python'", result)

    def test_grep_regex_timeout_reports_incomplete_coverage(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "adversarial.txt").write_text("a" * 100_000 + "!", encoding="utf-8")

            result = Workspace(root).grep("(a+)+$")

        self.assertIn("regex_timeout=true", result)
        self.assertIn("scan_complete=false", result)

    def test_grep_global_deadline_reports_incomplete_coverage(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "sample.txt").write_text("MATCH", encoding="utf-8")
            with patch("tools.MAX_SEARCH_SCAN_SECONDS", -1):
                result = Workspace(temp).grep("MATCH")

        self.assertIn("Zeitlimit", result)
        self.assertIn("scan_complete=false", result)

    def test_grep_includes_configurable_context_without_counting_context_as_hits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sample.txt").write_text(
                "before\nMATCH line\nafter\n", encoding="utf-8",
            )

            result = Workspace(root).grep("MATCH", context_lines=1)

        self.assertIn("1 Treffer:", result)
        self.assertIn("sample.txt:1 [Kontext]: before", result)
        self.assertIn("sample.txt:2 [Treffer]: MATCH line", result)
        self.assertIn("sample.txt:3 [Kontext]: after", result)

    def test_grep_reads_explicit_legacy_encoding_and_utf16_bom(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "legacy.txt").write_bytes("Grüße MATCH".encode("cp1252"))
            (root / "wide.txt").write_text("UTF16 MATCH", encoding="utf-16")

            legacy = Workspace(root).grep("MATCH", glob="legacy.txt", encoding="cp1252")
            wide = Workspace(root).grep("MATCH", glob="wide.txt", encoding="auto")

        self.assertIn("legacy.txt:1: Grüße MATCH", legacy)
        self.assertIn("wide.txt:1: UTF16 MATCH", wide)

    def test_grep_rejects_unknown_encoding_and_out_of_range_context(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sample.txt").write_text("MATCH", encoding="utf-8")

            with self.assertRaisesRegex(ToolError, "Encoding"):
                Workspace(root).grep("MATCH", encoding="not-a-real-codec")
            with self.assertRaisesRegex(ToolError, "context_lines"):
                Workspace(root).grep("MATCH", context_lines=6)

    def test_grep_paginates_matches_with_nonoverlapping_offsets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sample.txt").write_text("MATCH one\nMATCH two\nMATCH three\n", encoding="utf-8")

            first = Workspace(root).grep("MATCH", max_hits=1, offset=0)
            second = Workspace(root).grep("MATCH", max_hits=1, offset=1)
            last = Workspace(root).grep("MATCH", max_hits=1, offset=2)

        self.assertIn("sample.txt:1: MATCH one", first)
        self.assertIn("next_offset=1", first)
        self.assertIn("more=true", first)
        self.assertIn("sample.txt:2: MATCH two", second)
        self.assertIn("next_offset=2", second)
        self.assertIn("sample.txt:3: MATCH three", last)
        self.assertIn("more=false", last)

    def test_grep_context_output_stays_within_tool_budget_and_reports_cursor(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sample.txt").write_text(
                "\n".join(f"line {index} MATCH" for index in range(100)),
                encoding="utf-8",
            )

            result = Workspace(root).grep("MATCH", context_lines=5)

        self.assertLess(len(result), 9000)
        self.assertIn("max_hits wurde wegen", result)
        self.assertIn("next_offset=", result)
        self.assertIn("more=true", result)

    def test_grep_reports_scan_limit_only_after_confirming_an_extra_match(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "exact.py").write_text(
                "\n".join(["MATCH"] * 5000), encoding="utf-8",
            )
            exact = Workspace(root).grep("MATCH", max_hits=2)
            (root / "extra.py").write_text("MATCH\n", encoding="utf-8")
            limited = Workspace(root).grep("MATCH", max_hits=2)

        self.assertNotIn("Suche nach mehr als 5000 Treffern begrenzt", exact)
        self.assertIn("5000 Treffer:", exact)
        self.assertIn("Suche nach mehr als 5000 Treffern begrenzt", limited)
        self.assertIn("mindestens 4999 weitere", limited)

    def test_test_discovery_does_not_follow_external_junctions(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            external = Path(outside)
            (external / "test_private.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n def test_secret(self): self.fail('external test executed')\n",
                encoding="utf-8",
            )
            alias = Path(temp) / "tests"
            alias.mkdir()
            (alias / "__init__.py").write_text("", encoding="utf-8")
            (alias / "test_local.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n def test_local(self): pass\n",
                encoding="utf-8",
            )
            junction = alias / "external"
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(junction), str(external)],
                    capture_output=True, text=True, check=False,
                    encoding="utf-8", errors="replace",
                )
                if result.returncode:
                    self.skipTest(f"Could not create test junction: {result.stderr or result.stdout}")
            else:
                try:
                    junction.symlink_to(external, target_is_directory=True)
                except OSError as error:
                    self.skipTest(f"Could not create test symlink: {error}")
            ok, result = run_tests(Workspace(temp), "tests")
        self.assertTrue(ok, result)
        self.assertIn("Ran 1 test", result)
        self.assertNotIn("external test executed", result)

    def test_tests_directory_requires_init_for_portable_discovery(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp, "tests")
            root.mkdir()
            (root / "test_sample.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n def test_pass(self): pass\n",
                encoding="utf-8",
            )
            ok, output = run_tests(Workspace(temp), "tests")

        self.assertFalse(ok)
        self.assertIn("tests/__init__.py fehlt", output)

    def test_empty_discovery_path_is_reported_without_running_runner(self):
        with tempfile.TemporaryDirectory() as temp:
            ok, output = run_tests(Workspace(temp))

        self.assertFalse(ok)
        self.assertIn("KEINE TESTS GEFUNDEN", output)
        self.assertIn("Geprüfter Discovery-Pfad", output)

    def test_frozen_test_runner_bundles_unittest_mock(self):
        self.assertIn("unittest.mock", HIDDEN)

    def test_frozen_runner_uses_backend_test_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_sample.py").write_text("", encoding="utf-8")
            completed = __import__("subprocess").CompletedProcess(
                args=[], returncode=0, stdout="Ran 1 test\nOK", stderr="",
            )
            with patch("tools.subprocess.run", return_value=completed) as run:
                with patch.object(sys, "frozen", True, create=True):
                    ok, _ = run_tests(Workspace(temp))
            self.assertTrue(ok)
            self.assertIn("--run-unittest", run.call_args.args[0])

    def test_runs_unittest_suite_inside_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_sample.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                " def test_pass(self): self.assertEqual(2 + 2, 4)\n",
                encoding="utf-8",
            )
            ok, result = run_tests(Workspace(temp))
            self.assertTrue(ok, result)
            self.assertIn("Ran 1 test", result)

    def test_test_file_path_is_normalized_to_its_discovery_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "tests").mkdir()
            (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
            (root / "tests" / "test_sample.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                " def test_pass(self): self.assertEqual(2 + 2, 4)\n",
                encoding="utf-8",
            )

            ok, result = run_tests(Workspace(temp), "tests/test_sample.py")

        self.assertTrue(ok, result)
        self.assertIn("Ran 1 test", result)

    def test_missing_test_file_path_falls_back_only_to_one_unambiguous_project_suite(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            (tests / "test_site.py").write_text(
                "import unittest\nclass TestSite(unittest.TestCase):\n"
                " def test_page(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )

            ok, result = run_tests(Workspace(temp), "test_website.py")

        self.assertTrue(ok, result)
        self.assertIn("test_website.py nicht gefunden", result)
        self.assertIn("tests/test_site.py", result)
        self.assertIn("Ran 1 test", result)

    def test_missing_test_file_path_does_not_pick_between_multiple_suites(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            for filename in ("test_site.py", "test_theme.py"):
                (tests / filename).write_text(
                    "import unittest\nclass TestSample(unittest.TestCase):\n"
                    " def test_page(self): self.assertTrue(True)\n",
                    encoding="utf-8",
                )

            ok, result = run_tests(Workspace(temp), "test_website.py")

        self.assertFalse(ok)
        self.assertIn("Testordner existiert nicht", result)

    def test_source_file_path_falls_back_to_project_tests_instead_of_failing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "site.py").write_text("def main(): pass\n", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            (tests / "test_site.py").write_text(
                "import unittest\nclass TestSite(unittest.TestCase):\n"
                " def test_main(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            ok, output = run_tests(Workspace(temp), "site.py")

        self.assertTrue(ok, output)
        self.assertIn("site.py ist keine Testdatei", output)
        self.assertIn("Ran 1 test", output)

    def test_reports_failure_and_nonzero_status(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_sample.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                " def test_fail(self): self.assertEqual(2 + 2, 5)\n",
                encoding="utf-8",
            )
            ok, result = run_tests(Workspace(temp))
            self.assertFalse(ok)
            self.assertIn("FAILED", result)

    def test_failed_suite_explains_testcase_run_override(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_cli.py").write_text(
                "import subprocess, sys, unittest\n"
                "class TestCLI(unittest.TestCase):\n"
                " def run(self, args):\n"
                "  return subprocess.run([sys.executable, *list(args)])\n"
                " def test_example(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )

            ok, output = run_tests(Workspace(temp))

        self.assertFalse(ok)
        self.assertIn("TEST-RUNNER DIAGNOSE", output)
        self.assertIn("test_cli.py:3", output)
        self.assertIn("unittest.TestCase.run", output)
        self.assertIn("run_cli", output)

    def test_run_override_scan_suppresses_invalid_escape_warnings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_cli.py").write_text(r'''import unittest
class TestCLI(unittest.TestCase):
    def run(self, args):
        value = "C:\Program Files"
''', encoding="utf-8")
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", SyntaxWarning)
                diagnostics = _unittest_run_override_diagnostics(
                    Workspace(temp), root,
                )

        self.assertTrue(diagnostics)
        self.assertFalse(caught)

    def test_python_edit_validation_suppresses_invalid_escape_warnings(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", SyntaxWarning)
            result = validate_edited_file(
                "module.py", 'VALUE = "C:\\Program Files"\n',
            )

        self.assertEqual(result, "")
        self.assertFalse(caught)

    def test_failed_windows_script_launch_suggests_current_interpreter(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_cli.py").write_text(
                "import unittest\nclass TestCLI(unittest.TestCase):\n"
                " def test_launch(self): self.fail('subprocess.run')\n",
                encoding="utf-8",
            )
            failed = subprocess.CompletedProcess(
                args=[], returncode=1,
                stdout="subprocess.run failed: OSError: [WinError 193] invalid Win32 application",
                stderr="",
            )
            with patch("tools.subprocess.run", return_value=failed):
                ok, output = run_tests(Workspace(temp))

        self.assertFalse(ok)
        self.assertIn("sys.executable", output)

    def test_failed_relative_script_path_with_temp_cwd_suggests_absolute_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_cli.py").write_text(
                "import unittest\nclass TestCLI(unittest.TestCase):\n"
                " def test_launch(self): self.fail('script not found')\n",
                encoding="utf-8",
            )
            failed = subprocess.CompletedProcess(
                args=[], returncode=1,
                stdout=("python.exe: can't open file 'C:\\\\Temp\\\\task_tracker.py': "
                        "[Errno 2] No such file or directory"),
                stderr="",
            )
            with patch("tools.subprocess.run", return_value=failed):
                ok, output = run_tests(Workspace(temp))

        self.assertFalse(ok)
        self.assertIn("sys.executable", output)
        self.assertIn("absoluten", output.casefold())

    def test_cli_subcommand_parser_failure_names_unrecognized_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_cli.py").write_text(
                "import unittest\nclass TestCLI(unittest.TestCase):\n"
                " def test_list(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            failed = subprocess.CompletedProcess(
                args=[], returncode=2,
                stdout=("usage: task_tracker.py [-h] [--db DB]\n"
                        "task_tracker.py: error: unrecognized arguments: list"),
                stderr="",
            )
            with patch("tools.subprocess.run", return_value=failed):
                ok, output = run_tests(Workspace(temp))

        self.assertFalse(ok)
        self.assertIn("CLI-Parser", output)
        self.assertIn("list", output)

    def test_missing_external_dependency_suggests_offline_test_isolation(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "test_bot.py").write_text(
                "import unittest\nclass TestBot(unittest.TestCase):\n"
                " def test_import(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            failed = subprocess.CompletedProcess(
                args=[], returncode=1,
                stdout=("ModuleNotFoundError: No module named 'discord'"),
                stderr="",
            )
            with patch("tools.subprocess.run", return_value=failed):
                ok, output = run_tests(Workspace(temp))

        self.assertFalse(ok)
        self.assertIn("offline", output.casefold())
        self.assertIn("pip install", output.casefold())

    def test_failed_temp_directory_cleanup_suggests_managed_temporary_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test_cleanup.py").write_text(
                "import unittest\nclass TestCleanup(unittest.TestCase):\n"
                " def test_path(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            failed = subprocess.CompletedProcess(
                args=[], returncode=1,
                stdout="OSError: [WinError 145] directory is not empty in tearDown",
                stderr="",
            )
            with patch("tools.subprocess.run", return_value=failed):
                ok, output = run_tests(Workspace(temp))

        self.assertFalse(ok)
        self.assertIn("TemporaryDirectory", output)

    def test_reports_when_no_tests_are_discovered(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "test_sample.py").write_text(
                "class TestSample:\n"
                " def test_pass(self): assert 2 + 2 == 4\n",
                encoding="utf-8",
            )
            ok, result = run_tests(Workspace(temp))
            self.assertFalse(ok)
            self.assertIn("keine tests", result.lower())
            self.assertIn("unittest.TestCase", result)


class RunProjectCheckTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node ist nicht installiert")
    def test_node_test_executes_real_builtin_test_file(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            tests = Path(temp) / "tests"
            tests.mkdir()
            (tests / "app.test.js").write_text(
                "const { test } = require('node:test');\n"
                "const assert = require('node:assert/strict');\n"
                "test('real Node test runner', () => assert.equal(2 + 2, 4));\n",
                encoding="utf-8",
            )

            ok, output = run_project_check(Workspace(temp), "node", "test", "tests")

        self.assertTrue(ok, output)
        self.assertIn("PROJECT CHECK PASSED: node test", output)
        self.assertIn("real Node test runner", output)

    @unittest.skipUnless(shutil.which("node"), "node ist nicht installiert")
    def test_node_check_accepts_one_explicit_test_file(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            test_file = Path(temp) / "tests" / "app.test.cjs"
            test_file.parent.mkdir()
            test_file.write_text(
                "const { test } = require('node:test');\n"
                "test('explicit test path', () => {});\n",
                encoding="utf-8",
            )

            ok, output = run_project_check(
                Workspace(temp), "node", "test", "tests/app.test.cjs",
            )

        self.assertTrue(ok, output)
        self.assertIn("PROJECT CHECK PASSED: node test", output)
        self.assertIn("explicit test path", output)

    def test_node_test_uses_builtin_runner_on_project_test_files(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tests = root / "tests"
            tests.mkdir()
            test_file = tests / "app.test.js"
            test_file.write_text(
                "import test from 'node:test';\n"
                "test('app behavior', () => {});\n",
                encoding="utf-8",
            )
            completed = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="tests passed", stderr="",
            )
            with patch("tools.shutil.which", return_value="node.exe"), patch(
                "tools.subprocess.run", return_value=completed,
            ) as run_mock:
                ok, output = run_project_check(Workspace(temp), "node", "test")

        self.assertTrue(ok, output)
        self.assertIn("PROJECT CHECK PASSED: node test", output)
        self.assertEqual(run_mock.call_args.args[0], ["node.exe", "--test", str(test_file)])
        self.assertEqual(run_mock.call_args.kwargs["cwd"], str(root))

    def test_node_test_requires_a_discoverable_test_file(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            ok, output = run_project_check(Workspace(temp), "node", "test")

        self.assertFalse(ok)
        self.assertIn("Node-Testdatei", output)

    def test_node_project_check_normalizes_common_test_action_aliases(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tests = root / "tests"
            tests.mkdir()
            test_file = tests / "app.test.js"
            test_file.write_text(
                "import test from 'node:test'; test('ok', () => {});",
                encoding="utf-8",
            )
            completed = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="passed", stderr="",
            )
            with patch("tools.shutil.which", return_value="node.exe"), patch(
                    "tools.subprocess.run", return_value=completed) as run_mock:
                ok, output = run_project_check(Workspace(temp), "javascript", "tests")

        self.assertTrue(ok, output)
        self.assertIn("PROJECT CHECK PASSED: node test", output)
        self.assertEqual(run_mock.call_args.args[0], [
            "node.exe", "--test", str(test_file),
        ])

    def test_node_build_is_not_misrepresented_as_a_supported_action(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            ok, output = run_project_check(Workspace(temp), "node", "build")

        self.assertFalse(ok)
        self.assertIn("nur 'test'", output)

    def test_gradle_build_uses_workspace_wrapper_and_fixed_build_task(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "build.gradle").write_text("plugins { id 'java' }", encoding="utf-8")
            wrapper = root / "gradlew.bat"
            wrapper.write_text("@echo off\r\n", encoding="utf-8")
            completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="BUILD SUCCESSFUL", stderr="")
            with patch("tools.subprocess.run", return_value=completed) as run_mock:
                ok, output = run_project_check(Workspace(temp), "gradle", "build")

        self.assertTrue(ok, output)
        self.assertIn("BUILD SUCCESSFUL", output)
        self.assertEqual(run_mock.call_args.args[0][-2:], [str(wrapper), "build"])
        self.assertEqual(run_mock.call_args.kwargs["cwd"], str(root))
        self.assertFalse(run_mock.call_args.kwargs["shell"])

    def test_gradle_check_reports_missing_wrapper_and_system_gradle(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "build.gradle").write_text("plugins { id 'java' }", encoding="utf-8")
            with patch("tools.shutil.which", return_value=None):
                ok, output = run_project_check(Workspace(temp), "gradle", "test")

        self.assertFalse(ok)
        self.assertIn("Gradle ist nicht verfügbar", output)

    def test_npm_build_runs_only_the_declared_build_script(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "package.json").write_text('{"scripts":{"build":"vite build"}}', encoding="utf-8")
            completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="built", stderr="")
            with patch("tools.shutil.which", return_value="npm.exe"), patch(
                "tools.subprocess.run", return_value=completed,
            ) as run_mock:
                ok, output = run_project_check(Workspace(temp), "npm", "build")

        self.assertTrue(ok, output)
        build_call = next(
            call for call in run_mock.call_args_list
            if call.args[0] == ["npm.exe", "run", "build"]
        )
        self.assertFalse(build_call.kwargs["shell"])

    def test_failed_npm_test_reports_package_root_script_and_discovered_tests(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "tests"
            root.mkdir()
            (root / "package.json").write_text(
                json.dumps({"scripts": {"test": "node --test tests/app.test.cjs"}}),
                encoding="utf-8",
            )
            (root / "app.test.cjs").write_text(
                "require('node:test')('sample', () => {});\n", encoding="utf-8",
            )
            failed = subprocess.CompletedProcess(
                args=[], returncode=1, stdout="Cannot find tests/app.test.cjs", stderr="",
            )
            with patch("tools.shutil.which", return_value="npm.exe"), patch(
                "tools.subprocess.run", return_value=failed,
            ):
                ok, output = run_project_check(Workspace(temp), "npm", "test", "tests")

        self.assertFalse(ok)
        self.assertIn("package root: tests", output)
        self.assertIn("scripts.test: node --test tests/app.test.cjs", output)
        self.assertIn("app.test.cjs", output)

    def test_project_check_rejects_workspace_escape(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            ok, output = run_project_check(Workspace(temp), "gradle", "build", "../outside")

        self.assertFalse(ok)
        self.assertIn("Projektpfad ungueltig", output)

    def test_project_check_schema_exposes_fixed_actions(self):
        schema = next(schema["function"] for schema in TOOL_SCHEMAS
                      if schema.get("function", {}).get("name") == "run_project_check")
        props = schema["parameters"]["properties"]
        self.assertEqual(props["action"]["enum"], ["test", "build"])
        self.assertIn("gradle", props["system"]["enum"])
        self.assertIn("node", props["system"]["enum"])
        self.assertIn("python", props["system"]["enum"])

    def test_python_project_check_runs_pytest_and_returns_parseable_summary(self):
        from tools import run_project_check

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
            completed = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="2 passed, 1 skipped in 0.03s", stderr="",
            )
            with patch("tools.subprocess.run", return_value=completed) as run_mock:
                ok, output = run_project_check(Workspace(temp), "python", "test")

        self.assertTrue(ok, output)
        self.assertEqual(run_mock.call_args.args[0], [sys.executable, "-m", "pytest", "-q"])
        self.assertEqual(run_mock.call_args.kwargs["cwd"], str(root))
        self.assertEqual(extract_test_result_metrics(output), {
            "test_total": 3, "test_passed": 2, "test_failed": 0,
            "test_skipped": 1, "test_summary_format": "pytest",
        })


class BuildExeToolTests(unittest.TestCase):
    def test_frozen_backend_uses_configured_host_python_for_pyinstaller(self):
        from subprocess import CompletedProcess
        import json
        import tools

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            Path(temp, "game.py").write_text("print('ok')\n", encoding="utf-8")
            python = Path(temp, "host-python.exe")
            python.write_bytes(b"MZ")

            def fake_run(command, **kwargs):
                if "-c" in command:
                    return CompletedProcess(
                        command, 0,
                        json.dumps({"python": "3.13.14", "python_compiler": "MSC v.1944", "abi": "cp313", "pyinstaller": "6.22.3", "hooks": "2026.10", "platform": "win-amd64"}),
                        "",
                    )
                output_dir = Path(command[command.index("--distpath") + 1])
                output_dir.mkdir(parents=True, exist_ok=True)
                (output_dir / "game.exe").write_bytes(b"MZ")
                return CompletedProcess(command, 0, "build ok", "")

            with patch.object(tools.sys, "frozen", True, create=True), \
                    patch.object(tools.sys, "executable", str(Path(temp, "Infliction-Backend.exe"))), \
                    patch.dict(os.environ, {"INFLICTION_PYTHON": str(python)}), \
                    patch("tools.subprocess.run", side_effect=fake_run) as run:
                ok, result = build_exe(ws, "game.py", windowed=False)

        self.assertTrue(ok, result)
        command = run.call_args.args[0]
        self.assertEqual(command[0], str(python))
        self.assertEqual(command[1:3], ["-m", "PyInstaller"])

    def test_build_tool_invokes_pyinstaller_with_workspace_bound_paths(self):
        from subprocess import CompletedProcess
        import json
        import tools

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            Path(temp, "game.py").write_text("print('ok')\n", encoding="utf-8")

            def fake_run(command, **kwargs):
                if "-c" in command:
                    return CompletedProcess(
                        command, 0,
                        json.dumps({"python": "3.13.14", "python_compiler": "MSC v.1944", "abi": "cp313", "pyinstaller": "6.22.3", "hooks": "2026.10", "platform": "win-amd64"}),
                        "",
                    )
                output_dir = Path(command[command.index("--distpath") + 1])
                output_dir.mkdir(parents=True, exist_ok=True)
                (output_dir / "game.exe").write_bytes(b"MZ")
                return CompletedProcess(command, 0, "build ok", "")

            with patch("tools.subprocess.run", side_effect=fake_run) as run:
                ok, result = build_exe(ws, "game.py", windowed=False)
            provenance_summary = json.loads(next(
                line.partition(": ")[2] for line in result.splitlines()
                if line.startswith("BUILD_PROVENANCE: ")
            ))
            provenance = json.loads(
                (Path(temp) / provenance_summary["path"]).read_text(encoding="utf-8")
            )
            self.assertEqual(provenance["tool"]["version"],
                             "Python 3.13.14; PyInstaller 6.22.3; Hooks 2026.10")
            self.assertEqual(provenance["artifact"]["sha256"],
                             __import__("hashlib").sha256(b"MZ").hexdigest())

        self.assertTrue(ok, result)
        self.assertIn("dist/game.exe", result.replace("\\", "/"))
        command = run.call_args.args[0]
        self.assertIn("--onefile", command)
        self.assertIn("--console", command)
        self.assertIn("--noconfirm", command)
        self.assertNotIn("--clean", command)
        self.assertEqual(run.call_args.kwargs["cwd"], temp)

    def test_build_tool_reuses_scoped_cache_and_only_cleans_when_requested(self):
        from subprocess import CompletedProcess
        import json
        import tools

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            source = Path(temp, "game.py")
            source.write_text("print('first')\n", encoding="utf-8")
            toolchain = {
                "python": "3.13.14", "pyinstaller": "6.22.3", "platform": "win-amd64",
                "python_compiler": "MSC v.1944", "abi": "cp313", "hooks": "2026.10",
            }
            build_commands = []

            def fake_run(command, **kwargs):
                if "-c" in command:
                    return CompletedProcess(command, 0, json.dumps(toolchain), "")
                build_commands.append(command)
                output_dir = Path(command[command.index("--distpath") + 1])
                output_dir.mkdir(parents=True, exist_ok=True)
                (output_dir / "game.exe").write_bytes(b"MZ")
                work_dir = Path(command[command.index("--workpath") + 1])
                work_dir.mkdir(parents=True, exist_ok=True)
                (work_dir / "cached-analysis.bin").write_bytes(b"cache")
                return CompletedProcess(command, 0, "build ok", "")

            with patch("tools._run_subprocess_cancellable", side_effect=fake_run):
                first_ok, first_output = build_exe(ws, "game.py", windowed=False)
                source.write_text("print('changed')\n", encoding="utf-8")
                second_ok, second_output = build_exe(ws, "game.py", windowed=False)
                toolchain["pyinstaller"] = "6.23.0"
                version_ok, _ = build_exe(ws, "game.py", windowed=False)
                toolchain["hooks"] = "2026.11"
                hooks_ok, _ = build_exe(ws, "game.py", windowed=False)
                flags_ok, _ = build_exe(ws, "game.py", windowed=True)
                clean_ok, clean_output = build_exe(ws, "game.py", windowed=False, clean=True)

        self.assertTrue(all((first_ok, second_ok, version_ok, hooks_ok, flags_ok, clean_ok)))
        workpaths = [command[command.index("--workpath") + 1] for command in build_commands]
        self.assertEqual(workpaths[0], workpaths[1])
        self.assertNotEqual(workpaths[0], workpaths[2])
        self.assertNotEqual(workpaths[2], workpaths[3])
        self.assertNotEqual(workpaths[3], workpaths[4])
        self.assertEqual(workpaths[3], workpaths[5])
        self.assertTrue(all("--clean" not in command for command in build_commands[:-1]))
        self.assertIn("--clean", build_commands[-1])
        first_cache = json.loads(next(
            line.partition(": ")[2] for line in first_output.splitlines()
            if line.startswith("BUILD_CACHE: ")
        ))
        second_cache = json.loads(next(
            line.partition(": ")[2] for line in second_output.splitlines()
            if line.startswith("BUILD_CACHE: ")
        ))
        clean_cache = json.loads(next(
            line.partition(": ")[2] for line in clean_output.splitlines()
            if line.startswith("BUILD_CACHE: ")
        ))
        self.assertFalse(first_cache["workpath_preexisting"])
        self.assertTrue(second_cache["workpath_preexisting"])
        self.assertTrue(clean_cache["clean_requested"])

    def test_build_tool_schema_exposes_explicit_clean_override(self):
        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item.get("function", {}).get("name") == "build_exe")
        clean = schema["parameters"]["properties"]["clean"]
        self.assertEqual(clean["type"], "boolean")
        debug = schema["parameters"]["properties"]["debug"]
        self.assertEqual(debug["type"], "boolean")
        self.assertIn("cache", schema["description"].casefold())

    def test_build_tool_adds_pyinstaller_diagnostics_and_scopes_debug_cache(self):
        from subprocess import CompletedProcess
        import json

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            Path(temp, "game.py").write_text("print('ok')\n", encoding="utf-8")
            build_commands = []

            def fake_run(command, **kwargs):
                if "-c" in command:
                    return CompletedProcess(
                        command, 0,
                        json.dumps({
                            "python": "3.13.14", "python_compiler": "MSC v.1944",
                            "abi": "cp313", "pyinstaller": "6.22.3", "hooks": "2026.10",
                            "platform": "win-amd64",
                        }),
                        "",
                    )
                build_commands.append(command)
                output_dir = Path(command[command.index("--distpath") + 1])
                output_dir.mkdir(parents=True, exist_ok=True)
                (output_dir / "game.exe").write_bytes(b"MZ")
                return CompletedProcess(command, 0, "build ok", "")

            with patch("tools._run_subprocess_cancellable", side_effect=fake_run):
                normal_ok, normal_output = build_exe(ws, "game.py", windowed=False)
                debug_ok, debug_output = build_exe(ws, "game.py", windowed=False, debug=True)

        self.assertTrue(normal_ok and debug_ok)
        normal, debug = build_commands
        self.assertNotIn("--debug", normal)
        self.assertEqual(debug[debug.index("--debug") + 1], "all")
        self.assertNotEqual(
            normal[normal.index("--workpath") + 1],
            debug[debug.index("--workpath") + 1],
        )
        normal_cache = json.loads(next(
            line.partition(": ")[2] for line in normal_output.splitlines()
            if line.startswith("BUILD_CACHE: ")
        ))
        debug_cache = json.loads(next(
            line.partition(": ")[2] for line in debug_output.splitlines()
            if line.startswith("BUILD_CACHE: ")
        ))
        self.assertFalse(normal_cache["debug_requested"])
        self.assertTrue(debug_cache["debug_requested"])

    def test_build_tool_sets_explicit_python_optimization_and_scopes_cache(self):
        from subprocess import CompletedProcess
        import json

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            Path(temp, "game.py").write_text("print('ok')\n", encoding="utf-8")
            commands = []

            def fake_run(command, **kwargs):
                if "-c" in command:
                    return CompletedProcess(
                        command, 0,
                        json.dumps({
                            "python": "3.13.14", "python_compiler": "MSC v.1944",
                            "abi": "cp313", "pyinstaller": "6.22.3", "hooks": "2026.10",
                            "platform": "win-amd64",
                        }),
                        "",
                    )
                commands.append(command)
                output_dir = Path(command[command.index("--distpath") + 1])
                output_dir.mkdir(parents=True, exist_ok=True)
                (output_dir / "game.exe").write_bytes(b"MZ")
                return CompletedProcess(command, 0, "build ok", "")

            with patch("tools._run_subprocess_cancellable", side_effect=fake_run):
                default_ok, default_output = build_exe(ws, "game.py")
                optimized_ok, optimized_output = build_exe(
                    ws, "game.py", optimization_level=1,
                )

        self.assertTrue(default_ok and optimized_ok)
        default_command, optimized_command = commands
        self.assertEqual(default_command[default_command.index("--optimize") + 1], "0")
        self.assertEqual(optimized_command[optimized_command.index("--optimize") + 1], "1")
        self.assertNotEqual(
            default_command[default_command.index("--workpath") + 1],
            optimized_command[optimized_command.index("--workpath") + 1],
        )
        default_cache = json.loads(next(
            line.partition(": ")[2] for line in default_output.splitlines()
            if line.startswith("BUILD_CACHE: ")
        ))
        optimized_cache = json.loads(next(
            line.partition(": ")[2] for line in optimized_output.splitlines()
            if line.startswith("BUILD_CACHE: ")
        ))
        self.assertEqual(default_cache["optimization_level"], 0)
        self.assertEqual(optimized_cache["optimization_level"], 1)

    def test_build_tool_rejects_noncanonical_optimization_levels(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            Path(temp, "game.py").write_text("print('ok')\n", encoding="utf-8")
            for value in (True, -1, 3, "1"):
                with self.subTest(value=value):
                    ok, output = build_exe(ws, "game.py", optimization_level=value)
                    self.assertFalse(ok)
                    self.assertIn("optimization_level", output)

    def test_build_tool_rejects_pyinstaller_without_optimize_support(self):
        from subprocess import CompletedProcess
        import json

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            Path(temp, "game.py").write_text("print('ok')\n", encoding="utf-8")
            calls = []

            def fake_run(command, **kwargs):
                calls.append(command)
                return CompletedProcess(
                    command, 0,
                    json.dumps({
                        "python": "3.13.14", "python_compiler": "MSC v.1944",
                        "abi": "cp313", "pyinstaller": "6.5.0", "hooks": "2026.10",
                        "platform": "win-amd64",
                    }),
                    "",
                )

            with patch("tools._run_subprocess_cancellable", side_effect=fake_run):
                ok, output = build_exe(ws, "game.py")

        self.assertFalse(ok)
        self.assertIn("PyInstaller 6.6.0", output)
        self.assertEqual(len(calls), 1)

    def test_build_tool_schema_exposes_reproducible_optimization_level(self):
        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item.get("function", {}).get("name") == "build_exe")
        optimization = schema["parameters"]["properties"]["optimization_level"]
        self.assertEqual(optimization["type"], "integer")
        self.assertEqual(optimization["enum"], [0, 1, 2])

    def test_build_tool_rejects_cache_paths_outside_workspace(self):
        from subprocess import CompletedProcess
        from tools import ToolError
        import json

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            Path(temp, "game.py").write_text("print('ok')\n", encoding="utf-8")
            original_resolve = ws.resolve
            build_commands = []

            def resolve(path):
                normalized = str(path).replace("\\", "/")
                if normalized.startswith(".infliction-build/game/c"):
                    raise ToolError("Buildcache liegt ausserhalb des Workspaces.")
                return original_resolve(path)

            def fake_run(command, **kwargs):
                if "-c" in command:
                    return CompletedProcess(
                        command, 0,
                        json.dumps({"python": "3.13.14", "python_compiler": "MSC v.1944", "abi": "cp313", "pyinstaller": "6.22.3", "hooks": "2026.10", "platform": "win-amd64"}),
                        "",
                    )
                build_commands.append(command)
                output_dir = Path(command[command.index("--distpath") + 1])
                output_dir.mkdir(parents=True, exist_ok=True)
                (output_dir / "game.exe").write_bytes(b"MZ")
                return CompletedProcess(command, 0, "build ok", "")

            with patch.object(ws, "resolve", side_effect=resolve), \
                    patch("tools._run_subprocess_cancellable", side_effect=fake_run):
                ok, output = build_exe(ws, "game.py")

        self.assertFalse(ok)
        self.assertIn("Buildcache-Pfad", output)
        self.assertEqual(build_commands, [])

    def test_build_tool_rejects_missing_non_python_and_outside_entries(self):
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as other:
            ws = Workspace(temp)
            Path(temp, "game.txt").write_text("source", encoding="utf-8")

            for entry in ("missing.py", "game.txt", str(Path(other, "outside.py"))):
                with self.subTest(entry=entry):
                    ok, result = build_exe(ws, entry)
                    self.assertFalse(ok)
                    self.assertTrue(result)

    def test_build_executable_is_exposed_for_python_exe_requests(self):
        from agent import Agent
        names = {schema["function"]["name"] for schema in TOOL_SCHEMAS}
        self.assertIn("build_exe", names)
        agent_tools = {schema["function"]["name"] for schema in Agent(
            object(), workspace=None, model="test",
        )._tools_for_task("Create a Tkinter Windows EXE from game.py")}
        self.assertIn("build_exe", agent_tools)

    def test_exe_smoke_test_launches_built_program_with_bounded_probe(self):
        from subprocess import CompletedProcess

        class FinishedProcess:
            pid = 4321
            returncode = 0

            def __init__(self, command, **kwargs):
                self.command = command
                kwargs["stdout"].write(b"initialized")

            def wait(self, timeout=None):
                self.wait_timeout = timeout
                return 0

            def poll(self): return 0

            def kill(self): raise AssertionError("successful process must not be killed")

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            executable = Path(temp, "dist", "game.exe")
            executable.parent.mkdir()
            executable.write_bytes(b"MZ")
            with patch("tools.subprocess.Popen", side_effect=FinishedProcess) as popen, \
                    patch("tools.subprocess.run") as run:
                ok, result = verify_exe(ws, "dist/game.exe")

        self.assertTrue(ok, result)
        self.assertIn("Smoke-Test bestanden", result)
        self.assertEqual(popen.call_args.args[0], [str(executable), "--infliction-smoke-test"])
        self.assertEqual(popen.call_args.kwargs["env"]["INFLICTION_SMOKE_TEST"], "1")
        run.assert_not_called()

    def test_exe_smoke_timeout_allows_slow_onefile_startup(self):
        from subprocess import TimeoutExpired

        instances = []

        class ExtractingOnefileProcess:
            pid = 4325
            returncode = None

            def __init__(self, _command, **_kwargs):
                self.wait_timeout = None
                instances.append(self)

            def wait(self, timeout=None):
                self.wait_timeout = timeout
                if timeout < 15 and self.returncode is None:
                    raise TimeoutExpired("large.exe", timeout)
                self.returncode = 0
                return 0

            def poll(self): return self.returncode

            def kill(self): self.returncode = -9

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            executable = Path(temp, "large.exe")
            executable.write_bytes(b"MZ")
            with patch("tools.subprocess.Popen", side_effect=ExtractingOnefileProcess), \
                    patch("tools._terminate_process_tree"):
                ok, result = verify_exe(ws, "large.exe")

        self.assertTrue(ok, result)
        self.assertEqual(instances[0].wait_timeout, 30)

    def test_exe_smoke_test_accepts_and_closes_a_visible_gui_window(self):
        from subprocess import TimeoutExpired

        class GuiProcess:
            pid = 4324
            returncode = None

            def __init__(self, _command, **_kwargs): self.wait_calls = 0

            def wait(self, timeout=None):
                self.wait_calls += 1
                if self.wait_calls == 1:
                    raise TimeoutExpired("game.exe", timeout)
                self.returncode = 0
                return 0

            def poll(self): return self.returncode

            def kill(self): raise AssertionError("closed GUI must not be killed")

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            executable = Path(temp, "game.exe")
            executable.write_bytes(b"MZ")
            with patch("tools.subprocess.Popen", side_effect=GuiProcess), \
                    patch("tools._visible_window_for_process", return_value=4324), \
                    patch("tools._close_process_window") as close_window:
                ok, result = verify_exe(ws, "game.exe")

        self.assertTrue(ok, result)
        self.assertIn("GUI-Starttest bestanden", result)
        close_window.assert_called_once_with(4324)

    def test_exe_smoke_timeout_kills_windows_process_tree_without_waiting_on_inherited_pipes(self):
        from subprocess import CompletedProcess, TimeoutExpired

        class HungProcess:
            pid = 9876
            returncode = None

            def __init__(self, _command, **_kwargs): self.wait_calls = []

            def wait(self, timeout=None):
                self.wait_calls.append(timeout)
                if len(self.wait_calls) == 1:
                    raise TimeoutExpired("game.exe", timeout)
                self.returncode = -9
                return self.returncode

            def poll(self): return self.returncode

            def kill(self): self.returncode = -9

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            executable = Path(temp, "game.exe")
            executable.write_bytes(b"MZ")
            with patch("tools.os.name", "nt"), \
                    patch("tools.subprocess.Popen", side_effect=HungProcess), \
                    patch("tools.subprocess.run", return_value=CompletedProcess(
                        ["taskkill"], 0, "", "",
                    )) as kill_tree:
                ok, output = verify_exe(ws, "game.exe")

        self.assertFalse(ok)
        self.assertIn("Zeitlimit", output)
        self.assertEqual(kill_tree.call_args.args[0], [
            "taskkill", "/PID", "9876", "/T", "/F",
        ])
        self.assertEqual(kill_tree.call_args.kwargs["timeout"], 5)

    def test_exe_smoke_test_reports_hang_and_nonzero_exit(self):
        from subprocess import TimeoutExpired

        class HungProcess:
            pid = 4322
            returncode = None

            def __init__(self, _command, **_kwargs): self.wait_calls = 0

            def wait(self, timeout=None):
                self.wait_calls += 1
                if self.wait_calls == 1:
                    raise TimeoutExpired("game.exe", timeout)
                self.returncode = -9
                return -9

            def poll(self): return self.returncode

            def kill(self): self.returncode = -9

        class FailedProcess:
            pid = 4323
            returncode = 3

            def __init__(self, _command, **_kwargs): pass

            def wait(self, timeout=None): return 3

            def poll(self): return 3

            def kill(self): raise AssertionError("finished process must not be killed")

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            executable = Path(temp, "game.exe")
            executable.write_bytes(b"MZ")
            with patch("tools.subprocess.Popen", side_effect=HungProcess), \
                    patch("tools.subprocess.run"):
                ok, timeout = verify_exe(ws, "game.exe")
            with patch("tools.subprocess.Popen", side_effect=FailedProcess):
                failed, error = verify_exe(ws, "game.exe")

        self.assertFalse(ok)
        self.assertIn("Zeitlimit", timeout)
        self.assertFalse(failed)
        self.assertIn("Exit 3", error)

    def test_exe_smoke_test_is_internal_and_build_stays_on_exe_tasks(self):
        from agent import Agent

        names = {schema["function"]["name"] for schema in TOOL_SCHEMAS}
        self.assertIn("verify_exe", names)
        agent = Agent(object(), Workspace("."), "test")
        exe_tools = {schema["function"]["name"] for schema in agent._tools_for_task(
            "Create a Tkinter Windows EXE from game.py",
        )}
        chat_tools = {schema["function"]["name"] for schema in agent._tools_for_task(
            "Explain how a Python game works",
        )}
        self.assertIn("build_exe", exe_tools)
        self.assertNotIn("verify_exe", exe_tools)
        self.assertNotIn("verify_exe", chat_tools)


class WorkspaceChunkWriteTests(unittest.TestCase):
    def test_patch_file_applies_context_checked_unified_diff(self):
        from analysis_policy import is_mutating_call

        self.assertTrue(is_mutating_call("patch_file", {"path": "app.txt"}))
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "app.txt")
            target.write_text("first\nsecond\nthird\n", encoding="utf-8")
            patch_text = (
                "--- a/app.txt\n+++ b/app.txt\n@@ -1,3 +1,3 @@\n"
                " first\n-second\n+updated\n third\n"
            )

            ok, result = run_tool(ws, "patch_file", {
                "path": "app.txt", "patch": patch_text,
            })

            self.assertTrue(ok, result)
            self.assertEqual(target.read_text(encoding="utf-8"), "first\nupdated\nthird\n")

    def test_patch_file_rejects_context_mismatch_without_changing_file(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "app.txt")
            target.write_text("first\nsecond\n", encoding="utf-8")
            patch_text = (
                "--- a/app.txt\n+++ b/app.txt\n@@ -1,2 +1,2 @@\n"
                " wrong\n-second\n+updated\n"
            )

            ok, result = run_tool(ws, "patch_file", {
                "path": "app.txt", "patch": patch_text,
            })

            self.assertFalse(ok)
            self.assertIn("Kontext", result)
            self.assertEqual(target.read_text(encoding="utf-8"), "first\nsecond\n")

    def test_patch_file_adds_content_to_empty_file_with_final_newline(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "empty.txt")
            target.write_text("", encoding="utf-8")
            patch_text = (
                "--- a/empty.txt\n+++ b/empty.txt\n@@ -0,0 +1,1 @@\n+added\n"
            )

            ok, result = run_tool(ws, "patch_file", {
                "path": "empty.txt", "patch": patch_text,
            })

            self.assertTrue(ok, result)
            self.assertEqual(target.read_bytes(), b"added\n")

    def test_patch_file_preserves_mixed_line_endings_and_missing_final_newline(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "mixed.txt")
            target.write_bytes(b"first\r\nsecond\nthird")
            patch_text = (
                "--- a/mixed.txt\n+++ b/mixed.txt\n@@ -1,3 +1,3 @@\n"
                " first\n-second\n+updated\n third\n"
            )

            ok, result = run_tool(ws, "patch_file", {
                "path": "mixed.txt", "patch": patch_text,
            })

            self.assertTrue(ok, result)
            self.assertEqual(target.read_bytes(), b"first\r\nupdated\nthird")

    def test_patch_file_rejects_inconsistent_hunk_output_location(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "app.txt")
            target.write_text("first\nsecond\n", encoding="utf-8")
            patch_text = (
                "--- a/app.txt\n+++ b/app.txt\n@@ -1,1 +2,1 @@\n"
                "-first\n+updated\n"
            )

            ok, result = run_tool(ws, "patch_file", {
                "path": "app.txt", "patch": patch_text,
            })

            self.assertFalse(ok)
            self.assertIn("Hunk-Position", result)
            self.assertEqual(target.read_text(encoding="utf-8"), "first\nsecond\n")

    def test_patch_file_preserves_no_newline_after_replacing_final_line(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "last.txt")
            target.write_bytes(b"first\nlast")
            patch_text = (
                "--- a/last.txt\n+++ b/last.txt\n@@ -2,1 +2,1 @@\n"
                "-last\n\\ No newline at end of file\n"
                "+updated\n\\ No newline at end of file\n"
            )

            ok, result = run_tool(ws, "patch_file", {
                "path": "last.txt", "patch": patch_text,
            })

            self.assertTrue(ok, result)
            self.assertEqual(target.read_bytes(), b"first\nupdated")

    def test_patch_file_terminates_unterminated_context_before_added_line(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "last.txt")
            target.write_bytes(b"last")
            patch_text = (
                "--- a/last.txt\n+++ b/last.txt\n@@ -1,1 +1,2 @@\n"
                " last\n\\ No newline at end of file\n+added\n"
            )

            ok, result = run_tool(ws, "patch_file", {
                "path": "last.txt", "patch": patch_text,
            })

            self.assertTrue(ok, result)
            self.assertEqual(target.read_bytes(), b"last\nadded\n")

    def test_patch_file_applies_multiple_hunks_at_declared_locations(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "multi.txt")
            target.write_text("one\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
            patch_text = (
                "--- a/multi.txt\n+++ b/multi.txt\n"
                "@@ -1,1 +1,1 @@\n-one\n+ONE\n"
                "@@ -5,1 +5,1 @@\n-five\n+FIVE\n"
            )

            ok, result = run_tool(ws, "patch_file", {
                "path": "multi.txt", "patch": patch_text,
            })

            self.assertTrue(ok, result)
            self.assertEqual(
                target.read_text(encoding="utf-8"),
                "ONE\ntwo\nthree\nfour\nFIVE\n",
            )

    def test_patch_file_rejects_path_traversal_in_diff_header(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "app.txt")
            target.write_text("first\n", encoding="utf-8")
            patch_text = (
                "--- a/../secret.txt\n+++ b/../secret.txt\n@@ -1 +1 @@\n"
                "-first\n+changed\n"
            )

            ok, result = run_tool(ws, "patch_file", {
                "path": "app.txt", "patch": patch_text,
            })

            self.assertFalse(ok)
            self.assertIn("ungültigen Pfad", result)
            self.assertEqual(target.read_text(encoding="utf-8"), "first\n")

    def test_patch_file_detects_external_change_before_atomic_commit(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "app.txt")
            target.write_text("first\nsecond\n", encoding="utf-8")
            patch_text = (
                "--- a/app.txt\n+++ b/app.txt\n@@ -1,2 +1,2 @@\n"
                " first\n-second\n+updated\n"
            )
            hash_reader = Workspace._sha256_file

            def mutate_before_hash(path):
                target.write_text("external edit\n", encoding="utf-8")
                return hash_reader(path)

            with patch.object(Workspace, "_sha256_file", side_effect=mutate_before_hash):
                ok, result = run_tool(ws, "patch_file", {
                    "path": "app.txt", "patch": patch_text,
                })

            self.assertFalse(ok)
            self.assertIn("Konflikt", result)
            self.assertEqual(target.read_text(encoding="utf-8"), "external edit\n")

    def test_hash_file_reports_exact_sha256_for_binary_content_and_is_read_only(self):
        import hashlib
        from analysis_policy import is_mutating_call

        with tempfile.TemporaryDirectory() as temp:
            data = b"\x00binary\xff"
            Path(temp, "sample.bin").write_bytes(data)

            ok, result = run_tool(Workspace(temp), "hash_file", {"path": "sample.bin"})

            self.assertTrue(ok, result)
            self.assertIn(hashlib.sha256(data).hexdigest(), result)
            self.assertFalse(is_mutating_call("hash_file", {"path": "sample.bin"}))

    def test_write_file_supports_explicit_encoding_and_expected_hash(self):
        import hashlib

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            path = Path(temp, "legacy.txt")
            original = "Grüße\n".encode("cp1252")
            path.write_bytes(original)

            schema = next(
                item["function"] for item in TOOL_SCHEMAS
                if item["function"]["name"] == "write_file"
            )
            properties = schema["parameters"]["properties"]
            self.assertIn("encoding", properties)
            self.assertIn("expected_sha256", properties)
            ok, result = run_tool(ws, "write_file", {
                "path": "legacy.txt", "content": "München\n", "encoding": "cp1252",
                "expected_sha256": hashlib.sha256(original).hexdigest(),
            })

            self.assertTrue(ok, result)
            self.assertEqual(path.read_bytes(), "München\n".encode("cp1252"))

    def test_write_file_rejects_stale_expected_hash_without_replacing_current_file(self):
        import hashlib

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            path = Path(temp, "app.txt")
            original = b"original\n"
            path.write_bytes(original)
            stale_hash = hashlib.sha256(original).hexdigest()
            path.write_bytes(b"newer external edit\n")

            with self.assertRaisesRegex(ToolError, "Konflikt"):
                ws.write_file("app.txt", "agent edit\n", expected_sha256=stale_hash)

            self.assertEqual(path.read_bytes(), b"newer external edit\n")

    def test_replace_in_file_rejects_stale_expected_hash(self):
        import hashlib

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            path = Path(temp, "app.txt")
            original = b"value = 1\n"
            path.write_bytes(original)
            stale_hash = hashlib.sha256(original).hexdigest()
            path.write_bytes(b"value = 2\n")

            with self.assertRaisesRegex(ToolError, "Konflikt"):
                ws.replace_in_file(
                    "app.txt", "value = 2", "value = 3",
                    expected_sha256=stale_hash,
                )

            self.assertEqual(path.read_bytes(), b"value = 2\n")

    def test_create_file_is_create_only_and_uses_atomic_new_file_commit(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "new.txt")

            result = ws.create_file("new.txt", "created\n")

            self.assertIn("Erstellt", result)
            self.assertEqual(target.read_text(encoding="utf-8"), "created\n")
            with self.assertRaisesRegex(ToolError, "existiert bereits"):
                ws.create_file("new.txt", "replacement\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "created\n")

    def test_create_file_is_registered_as_a_mutating_agent_tool(self):
        from analysis_policy import is_mutating_call

        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item["function"]["name"] == "create_file"
        )
        self.assertIn("encoding", schema["parameters"]["properties"])
        self.assertTrue(is_mutating_call("create_file", {"path": "new.txt"}))
        with tempfile.TemporaryDirectory() as temp:
            ok, result = run_tool(Workspace(temp), "create_file", {
                "path": "new.txt", "content": "created\n",
            })
            self.assertTrue(ok, result)
            self.assertEqual(Path(temp, "new.txt").read_text(encoding="utf-8"), "created\n")

    def test_create_file_removes_staging_file_when_atomic_commit_fails(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            with patch("tools.os.link", side_effect=OSError("link unavailable")):
                with self.assertRaisesRegex(ToolError, "atomar"):
                    ws.create_file("new.txt", "created\n")

            self.assertFalse(Path(temp, "new.txt").exists())
            self.assertEqual(list(Path(temp).glob(".new.txt.*.tmp")), [])

    def test_read_file_line_ranges_keep_absolute_line_numbers_and_bounds(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "lines.txt").write_text(
                "first\nsecond\nthird\nfourth\n", encoding="utf-8",
            )

            output = Workspace(temp).read_file("lines.txt", offset=2, limit=2)

            self.assertIn("Zeilen 2-3 von 4", output)
            self.assertIn("2| second", output)
            self.assertIn("3| third", output)
            self.assertNotIn("1| first", output)
            self.assertNotIn("4| fourth", output)

    def test_read_file_detects_utf16_bom_and_reports_encoding(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp, "legacy.txt")
            target.write_bytes(b"\xff\xfe" + "erste\nzweite\n".encode("utf-16-le"))

            output = Workspace(temp).read_file("legacy.txt")

            self.assertIn("Encoding: utf-16", output)
            self.assertIn("1| erste", output)
            self.assertIn("2| zweite", output)

    def test_read_file_supports_explicit_legacy_encoding(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "legacy.txt").write_bytes("Grüße\n".encode("cp1252"))

            output = Workspace(temp).read_file("legacy.txt", encoding="cp1252")

            self.assertIn("Encoding: cp1252 (explicit)", output)
            self.assertIn("Grüße", output)

    def test_read_file_reports_uncertain_legacy_encoding_instead_of_calling_it_binary(self):
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "legacy.txt").write_bytes("Grüße für Prüfung".encode("cp1252"))

            with self.assertRaisesRegex(ToolError, r"Encoding unsicher.*encoding="):
                Workspace(temp).read_file("legacy.txt")

    def test_workspace_resolves_accidentally_repeated_root_prefix(self):
        with tempfile.TemporaryDirectory(prefix="agent-workspace-") as temp:
            ws = Workspace(temp)

            resolved = ws.resolve(f"{ws.root.name}/reader.py")

            self.assertEqual(resolved, ws.root / "reader.py")

    def test_model_write_tool_rejects_empty_python_files(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)

            ok, output = run_tool(ws, "write_file", {
                "path": "task_tracker.py", "content": "",
            })

            self.assertFalse(ok)
            self.assertIn("leer", output.casefold())
            self.assertFalse(Path(temp, "task_tracker.py").exists())

    def test_model_python_write_rejects_syntax_errors_before_creating_file(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            ok, output = run_tool(ws, "write_file", {
                "path": "tests/test_broken.py", "content": "def test_broken(:\n    pass\n",
            })

            self.assertFalse(ok)
            self.assertIn("Syntaxfehler", output)
            self.assertIn("Zeile 1", output)
            self.assertFalse(Path(temp, "tests/test_broken.py").exists())

    def test_model_can_explicitly_stage_incomplete_python_then_validate_final_append(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            staged = run_tool(ws, "write_file", {
                "path": "app.py", "content": "def value():\n", "validate_syntax": False,
            })
            completed = run_tool(ws, "append_file", {
                "path": "app.py", "content": "    return 42\n", "validate_syntax": True,
            })

            self.assertTrue(staged[0], staged[1])
            self.assertTrue(completed[0], completed[1])
            self.assertEqual(Path(temp, "app.py").read_text(encoding="utf-8"),
                             "def value():\n    return 42\n")

    def test_model_python_replace_rejects_syntax_errors_without_changing_file(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            Path(temp, "app.py").write_text("value = 1\n", encoding="utf-8")
            ok, output = run_tool(ws, "replace_in_file", {
                "path": "app.py", "old_text": "value = 1", "new_text": "value = )",
            })

            self.assertFalse(ok)
            self.assertIn("Syntaxfehler", output)
            self.assertEqual(Path(temp, "app.py").read_text(encoding="utf-8"), "value = 1\n")

    def test_delete_refuses_internal_directory_junction_without_deleting_target(self):
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp) / "project"
            target = project / "target"
            target.mkdir(parents=True)
            marker = target / "keep.txt"
            marker.write_text("keep", encoding="utf-8")
            alias = project / "alias"
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(alias), str(target)],
                    capture_output=True, text=True, check=False,
                    encoding="utf-8", errors="replace",
                )
                if result.returncode:
                    self.skipTest(f"Could not create test junction: {result.stderr or result.stdout}")
            else:
                try:
                    alias.symlink_to(target, target_is_directory=True)
                except OSError as error:
                    self.skipTest(f"Could not create test symlink: {error}")

            workspace = Workspace(temp)
            with self.assertRaises(ToolError):
                workspace.delete_path("project/alias", recursive=True)
            self.assertTrue(marker.exists())
            self.assertTrue(alias.exists())


    def test_recursive_delete_and_directory_rename_reject_external_junctions(self):
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            external = Path(outside)
            secret = external / "private-marker.txt"
            secret.write_text("keep", encoding="utf-8")
            project = Path(temp) / "project"
            project.mkdir()
            alias = project / "external"
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(alias), str(external)],
                    capture_output=True, text=True, check=False,
                    encoding="utf-8", errors="replace",
                )
                if result.returncode:
                    self.skipTest(f"Could not create test junction: {result.stderr or result.stdout}")
            else:
                try:
                    alias.symlink_to(external, target_is_directory=True)
                except OSError as error:
                    self.skipTest(f"Could not create test symlink: {error}")

            ws = Workspace(temp)
            with self.assertRaises(ToolError):
                ws.delete_path("project", recursive=True)
            with self.assertRaises(ToolError):
                ws.rename_path("project", "renamed")
            self.assertTrue(secret.exists())
            self.assertTrue(project.exists())

    def test_workspace_listing_and_grep_do_not_follow_external_directory_junctions(self):
        from tools import children

        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            root = Path(temp)
            external = Path(outside)
            (external / "private-marker.txt").write_text("EXTERNAL_PRIVATE_MARKER", encoding="utf-8")
            alias = root / "linked-directory"
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(alias), str(external)],
                    capture_output=True, text=True, check=False,
                    encoding="utf-8", errors="replace",
                )
                if result.returncode:
                    self.skipTest(f"Could not create test junction: {result.stderr or result.stdout}")
            else:
                try:
                    alias.symlink_to(external, target_is_directory=True)
                except OSError as error:
                    self.skipTest(f"Could not create test symlink: {error}")

            workspace = Workspace(temp)
            listing = workspace.list_dir(".", depth=4)
            tree = children(workspace, ".", depth=4)
            search = workspace.grep("EXTERNAL_PRIVATE_MARKER")

            self.assertNotIn("private-marker.txt", listing)
            self.assertNotIn("private-marker.txt", repr(tree))
            self.assertIn("Keine Treffer", search)

    def test_replace_in_file_replaces_one_exact_match(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            ws.write_file("test_budget.py", "assertFalse(validate_entry(item))\n")

            result = ws.replace_in_file(
                "test_budget.py", "assertFalse(validate_entry(item))",
                "assertFalse(validate_entry(item)[0])",
            )

            self.assertEqual(
                Path(temp, "test_budget.py").read_text(encoding="utf-8"),
                "assertFalse(validate_entry(item)[0])\n",
            )
            self.assertIn("Ersetzt 1", result)

    def test_replace_in_file_rejects_missing_or_ambiguous_text_without_writing(self):
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            original = "assertFalse(check(a))\nassertFalse(check(b))\n"
            ws.write_file("tests.py", original)

            with self.assertRaises(ToolError):
                ws.replace_in_file("tests.py", "not present", "replacement")
            with self.assertRaises(ToolError):
                ws.replace_in_file("tests.py", "assertFalse", "assertTrue")

            self.assertEqual(Path(temp, "tests.py").read_text(encoding="utf-8"), original)

    def test_replace_in_file_reports_nearest_source_context_when_text_is_missing(self):
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            original = "def make_move(index):\n    accepted, message = game.make_move(index)\n    return accepted, message\n"
            ws.write_file("game.py", original)

            with self.assertRaises(ToolError) as raised:
                ws.replace_in_file(
                    "game.py", "accepted, result = game.make_move(index)",
                    "accepted, result = game.make_move(0)",
                )

            self.assertIn("Aehnlicher Abschnitt", str(raised.exception))
            self.assertIn("accepted, message = game.make_move(index)", str(raised.exception))
            self.assertEqual(Path(temp, "game.py").read_text(encoding="utf-8"), original)

    def test_replace_in_file_recovers_whitespace_only_multiline_block(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            original = "def run():\n    value = 1\n    return value\n"
            ws.write_file("app.py", original)

            result = ws.replace_in_file(
                "app.py",
                "def run():\nvalue = 1\nreturn value",
                "def run():\nvalue = 2\nreturn value",
            )

            self.assertIn("flexible", result)
            self.assertEqual(
                Path(temp, "app.py").read_text(encoding="utf-8"),
                "def run():\n    value = 2\n    return value\n",
            )

    def test_replace_in_file_recovers_near_multiline_block_with_fuzzy_match(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            original = (
                "def calculate(value):\n"
                "    result = value + 1\n"
                "    return result\n"
            )
            ws.write_file("calc.py", original)

            result = ws.replace_in_file(
                "calc.py",
                "def calculate(value):\n"
                "    result = value + 2\n"
                "    return result",
                "def calculate(value):\n"
                "    result = value + 10\n"
                "    return result",
            )

            self.assertIn("fuzzy", result)
            self.assertEqual(
                Path(temp, "calc.py").read_text(encoding="utf-8"),
                "def calculate(value):\n"
                "    result = value + 10\n"
                "    return result\n",
            )

    def test_replace_in_file_rejects_ambiguous_multiline_fuzzy_match(self):
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            original = (
                "def first():\n    return alpha\n"
                "def second():\n    return beta\n"
            )
            ws.write_file("module.py", original)

            with self.assertRaises(ToolError):
                ws.replace_in_file(
                    "module.py",
                    "def first():\n    return gamma",
                    "def first():\n    return delta",
                )
            self.assertEqual(Path(temp, "module.py").read_text(encoding="utf-8"), original)

    def test_replace_in_file_rejects_noop_and_outside_workspace(self):
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            ws = Workspace(temp)
            ws.write_file("app.py", "value = 1\n")
            with self.assertRaises(ToolError):
                ws.replace_in_file("app.py", "value = 1", "value = 1")
            with self.assertRaises(ToolError):
                ws.replace_in_file(str(Path(outside, "app.py")), "x", "y")
            with self.assertRaises(ToolError):
                ws.replace_in_file("app.py", "value", "changed", expected_count=1.5)
            with self.assertRaises(ToolError):
                ws.replace_in_file("app.py", "value", "changed", expected_count=True)
            self.assertEqual(Path(temp, "app.py").read_text(encoding="utf-8"), "value = 1\n")

    def test_write_file_accepts_a_complete_source_file_larger_than_append_chunks(self):
        from tools import MAX_FILE_WRITE_CHARS

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            content = "x" * 8500

            result = ws.write_file("app.py", content)

            self.assertEqual(Path(temp, "app.py").read_text(encoding="utf-8"), content)
            self.assertIn("Erstellt", result)
            self.assertGreater(MAX_FILE_WRITE_CHARS, 8500)

    def test_write_file_keeps_original_intact_when_atomic_replace_fails(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            target = Path(temp, "app.py")
            target.write_text("original = True\n", encoding="utf-8")
            original_replace = Path.replace

            def fail_target_replace(source, destination):
                if Path(destination) == target:
                    raise OSError("simulated replace failure")
                return original_replace(source, destination)

            with patch.object(Path, "replace", fail_target_replace):
                with self.assertRaises(OSError):
                    ws.write_file("app.py", "new = True\n")

            self.assertEqual(target.read_text(encoding="utf-8"), "original = True\n")
            self.assertEqual(list(Path(temp).glob(".app.py.*.tmp")), [])

    def test_append_file_appends_only_to_an_existing_workspace_file(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            ws.write_file("src/bot.py", "first\n")
            result = ws.append_file("src/bot.py", "second\n")
            self.assertEqual(Path(temp, "src", "bot.py").read_text(encoding="utf-8"), "first\nsecond\n")
            self.assertIn("angehaengt", result.lower())

    def test_append_file_does_not_duplicate_an_existing_tail_block(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            ws.write_file("src/bot.py", "def main():\n    pass\n")
            block = "\nif __name__ == \"__main__\":\n    main()\n"
            ws.append_file("src/bot.py", block)

            result = ws.append_file("src/bot.py", block, validate_syntax=True)

            content = Path(temp, "src", "bot.py").read_text(encoding="utf-8")
            self.assertEqual(content.count('if __name__ == "__main__":'), 1)
            self.assertIn("bereits vorhanden", result.lower())

    def test_append_file_rejects_missing_files_and_oversized_chunks(self):
        from tools import MAX_FILE_WRITE_CHARS, MAX_WRITE_CHARS, ToolError
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)
            with self.assertRaises(ToolError):
                ws.append_file("missing.py", "value = 1\n")
            ws.write_file("bot.py", "")
            with self.assertRaises(ToolError):
                ws.append_file("bot.py", "x" * (MAX_WRITE_CHARS + 1))
            with self.assertRaises(ToolError):
                ws.write_file("oversized.py", "x" * (MAX_FILE_WRITE_CHARS + 1))


class PostEditValidationTests(unittest.TestCase):
    def test_truncated_javascript_string_is_detected_with_excerpt(self):
        from tools import validate_edited_file

        content = (
            "document.addEventListener('DOMContentLoaded', () => {\n"
            "  const tabs = document.querySelectorAll('.menu-btn');\n"
            + "  // keyboard setup\n" * 20
            + "  tab.setAttribute('aria-sel"
        )
        error = validate_edited_file("robrun_menu.js", content)

        self.assertIn("robrun_menu.js", error)
        self.assertIn("nicht geschlossener String", error)
        self.assertIn("aria-sel", error)
        self.assertIn("Zeile", error)

    def test_valid_javascript_css_html_and_json_pass(self):
        from tools import validate_edited_file

        self.assertEqual(validate_edited_file(
            "menu.js", "const x = 1;\nif (x) { console.log('ok'); }\n",
        ), "")
        self.assertEqual(validate_edited_file(
            "menu.css", ".card { color: red; }\n.card:hover { color: blue; }\n",
        ), "")
        self.assertEqual(validate_edited_file(
            "menu.html", "<!DOCTYPE html><html><body><div>x</div></body></html>",
        ), "")
        self.assertEqual(validate_edited_file("menu.json", '{"a": [1, 2]}'), "")

    def test_unbalanced_blocks_and_invalid_json_are_reported(self):
        from tools import validate_edited_file

        self.assertIn("nicht geschlossenes", validate_edited_file(
            "menu.js", "function open() { if (true) { return 1; }\n",
        ))
        self.assertIn("nicht geschlossenes", validate_edited_file(
            "menu.css", ".card { color: red;\n",
        ))
        self.assertIn("nicht geschlossenes <html>", validate_edited_file(
            "menu.html", "<html><body><div>x</div></body>",
        ))
        self.assertIn("ungueltiges JSON", validate_edited_file("data.json", "{oops"))

    def test_escaped_newline_keeps_line_numbers_correct(self):
        from tools import validate_edited_file

        error = validate_edited_file(
            "menu.js", "const x = 'a\\\nb';\nconst y = 'open",
        )
        self.assertIn("ab Zeile 3", error)

    def test_unknown_suffixes_are_not_validated(self):
        from tools import validate_edited_file

        self.assertEqual(validate_edited_file("notes.txt", "beliebiger Text {"), "")


if __name__ == "__main__":
    unittest.main()
