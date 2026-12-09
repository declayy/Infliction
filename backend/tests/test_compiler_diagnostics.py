from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from compiler_diagnostics import parse_compiler_diagnostics
from tools import Workspace, run_project_check


class CompilerDiagnosticsTests(unittest.TestCase):
    def test_parses_msvc_typescript_gcc_go_and_rust_diagnostics(self):
        output = "\n".join((
            "src/app.ts(12,5): error TS2345: Type mismatch",
            "C:\\src\\main.cpp(8,3): warning C4100: unused parameter",
            "src/native.c:4:7: fatal error: missing.h: No such file",
            "cmd/main.go:9:2: undefined: missing",
            "error[E0425]: cannot find value `x` in this scope",
            " --> src/lib.rs:3:9",
        ))

        result = parse_compiler_diagnostics(output)

        self.assertEqual(result["diagnostics_total"], 5)
        by_path = {row["path"]: row for row in result["diagnostics"]}
        self.assertEqual(by_path["src/app.ts"]["severity"], "error")
        self.assertEqual(by_path["src/app.ts"]["code"], "TS2345")
        self.assertEqual(by_path["C:\\src\\main.cpp"]["severity"], "warning")
        self.assertEqual(by_path["src/native.c"]["severity"], "error")
        self.assertEqual(by_path["cmd/main.go"]["message"], "undefined: missing")
        self.assertEqual(by_path["src/lib.rs"]["code"], "E0425")
        self.assertEqual(by_path["src/lib.rs"]["line"], 3)

    def test_ignores_non_diagnostic_lines_and_caps_large_reports(self):
        output = "npm ERR! build failed\n\x1b[31msrc/ansi.ts(2,3): error TS1234: colored\x1b[0m\n" + "\n".join(
            f"src/file{i}.ts({i + 1},2): error TS1000: failure {i}"
            for i in range(130)
        )

        result = parse_compiler_diagnostics(output)

        self.assertEqual(result["diagnostics_total"], 131)
        self.assertEqual(len(result["diagnostics"]), 100)
        self.assertTrue(result["diagnostics_truncated"])

    def test_project_check_attaches_structured_diagnostics_from_full_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "package.json").write_text(
                json.dumps({"scripts": {"build": "tsc --noEmit"}}), encoding="utf-8",
            )
            compiler_output = "src/app.ts(12,5): error TS2345: Type mismatch\n" + ("irrelevant build output\n" * 500)
            with patch("tools._run_subprocess_cancellable", return_value=SimpleNamespace(
                stdout=compiler_output, stderr="", returncode=1,
            )):
                ok, result = run_project_check(Workspace(str(root)), "npm", "build")

        self.assertFalse(ok)
        self.assertIn("PROJECT CHECK FAILED", result)
        self.assertIn("COMPILER_DIAGNOSTICS_JSON", result)
        payload = json.loads(result.split("COMPILER_DIAGNOSTICS_JSON\n", 1)[1])
        self.assertEqual(payload["diagnostics"][0]["path"], "src/app.ts")
        self.assertEqual(payload["diagnostics"][0]["line"], 12)
        self.assertEqual(payload["diagnostics"][0]["severity"], "error")

    def test_maven_project_check_returns_structured_compiler_diagnostics(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "pom.xml").write_text("<project/>", encoding="utf-8")
            compiler_output = (
                "[ERROR] C:\\repo\\src\\Main.java:[18,9] cannot find symbol\n"
            )
            with patch("tools.shutil.which", return_value="mvn"), patch(
                "tools._run_subprocess_cancellable",
                return_value=SimpleNamespace(stdout=compiler_output, stderr="", returncode=1),
            ):
                ok, result = run_project_check(Workspace(str(root)), "maven", "build")

        self.assertFalse(ok)
        payload = json.loads(result.split("COMPILER_DIAGNOSTICS_JSON\n", 1)[1])
        self.assertEqual(payload["diagnostics"][0]["path"], "C:\\repo\\src\\Main.java")
        self.assertEqual(payload["diagnostics"][0]["line"], 18)
        self.assertEqual(payload["diagnostics"][0]["column"], 9)
        self.assertEqual(payload["diagnostics"][0]["source"], "maven")

    def test_parses_maven_compiler_plugin_bracket_locations(self):
        output = "[ERROR] C:\\repo with spaces\\src\\Main.java:[18,9] cannot find symbol"

        result = parse_compiler_diagnostics(output)

        self.assertEqual(result["diagnostics_total"], 1)
        self.assertEqual(result["diagnostics"][0], {
            "path": "C:\\repo with spaces\\src\\Main.java",
            "line": 18,
            "column": 9,
            "severity": "error",
            "code": None,
            "source": "maven",
            "message": "cannot find symbol",
        })

    def test_parses_gradle_kotlin_file_uri_and_decodes_windows_path(self):
        output = "e: file:///C:/repo%20with%20spaces/src/Main.kt: (7, 13): Unresolved reference 'item'"

        result = parse_compiler_diagnostics(output)

        self.assertEqual(result["diagnostics_total"], 1)
        self.assertEqual(result["diagnostics"][0], {
            "path": "C:/repo with spaces/src/Main.kt",
            "line": 7,
            "column": 13,
            "severity": "error",
            "code": None,
            "source": "kotlin",
            "message": "Unresolved reference 'item'",
        })


if __name__ == "__main__":
    unittest.main()
