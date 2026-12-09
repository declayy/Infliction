import json
import os
import re
import sqlite3
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
import builtins
from contextlib import contextmanager
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import reverse_toolkit
from tools import TOOL_SCHEMAS, Workspace, reverse_toolkit_tool, run_tool


@contextmanager
def _patch_import_modules(modules):
    """Stub selected imports without clearing native extension modules from sys.modules."""
    real_import = builtins.__import__

    def replacement(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0 and name in modules:
            return modules[name]
        return real_import(name, globals, locals, fromlist, level)

    with mock.patch("builtins.__import__", side_effect=replacement):
        yield


def _write_ghidra_journal(project: Path, payload: dict):
    journals = list((project / "decompiled").glob("page-*.jsonl"))
    if not journals:
        raise AssertionError("Ghidra page journal was not created")
    journal = max(journals, key=lambda item: item.stat().st_mtime_ns)
    functions = payload.get("functions", [])
    meta = {
        "kind": "meta",
        "total_functions": payload.get("total_functions", payload.get("matched", len(functions))),
        "offset": payload.get("offset", 0),
        "limit": payload.get("limit", 200),
    }
    for field in ("decompilation_mode", "estimated_body_bytes", "decompilable_functions"):
        if field in payload:
            meta[field] = payload[field]
    lines = [json.dumps(meta)] + [json.dumps(item) for item in functions]
    journal.write_text("\n".join(lines) + "\n", encoding="utf-8")


class ReverseToolkitTests(unittest.TestCase):
    def test_csharp_parser_uses_installed_tree_sitter_language_name(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "Widget.cs"
            sample.write_text("class Widget { int Paint() { return 1; } }", encoding="utf-8")

            payload = json.loads(reverse_toolkit.roslyn_treesitter(str(sample)))

        self.assertTrue(payload["success"])
        self.assertEqual(payload["tree_sitter"]["language"], "csharp")

    def test_targeted_rizin_decompile_uses_exact_function_and_never_substitutes_entry(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            with mock.patch.object(reverse_toolkit, "_which", return_value="C:/tools/rizin.exe"), \
                    mock.patch.object(reverse_toolkit, "_run", return_value={
                        "ok": True, "output": "ERROR: Cannot find function",
                    }) as run:
                payload = json.loads(reverse_toolkit.rizin_decompile(
                    str(sample), function="FUN_18001234",
                ))

        self.assertFalse(payload["success"])
        self.assertEqual(run.call_count, 1)
        command = run.call_args.args[0]
        self.assertIn("pdg @ 0x18001234", command[4])
        self.assertNotIn("entry0", command[4])

    def test_targeted_radare2_decompile_uses_exact_function_and_never_substitutes_entry(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            with mock.patch.object(reverse_toolkit, "_which", return_value="C:/tools/r2.exe"), \
                    mock.patch.object(reverse_toolkit, "_run", return_value={
                        "ok": True, "output": "ERROR: Cannot find function",
                    }) as run:
                payload = json.loads(reverse_toolkit.radare2_decompile(
                    str(sample), function="FUN_18001234",
                ))

        self.assertFalse(payload["success"])
        self.assertEqual(run.call_count, 1)
        command = run.call_args.args[0]
        self.assertIn("pdg @ 0x18001234", command[4])
        self.assertNotIn("entry0", command[4])

    def test_decompiler_function_reference_maps_addresses_and_rejects_commands(self):
        self.assertEqual(
            reverse_toolkit._decompiler_function_reference("FUN_18001234"),
            "0x18001234",
        )
        self.assertEqual(
            reverse_toolkit._decompiler_function_reference("sym.imp.foo"),
            "sym.imp.foo",
        )
        with self.assertRaises(reverse_toolkit.ReverseToolkitError):
            reverse_toolkit._decompiler_function_reference("foo; wx 90")

    def test_ida_function_name_is_embedded_as_a_safe_python_literal(self):
        import ast

        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            injected_name = 'missing"\nimport os\nos.system("whoami")\ntarget="'
            with mock.patch.object(reverse_toolkit, "_which", return_value="C:/tools/idat64.exe"), \
                    mock.patch.object(reverse_toolkit, "_run", return_value={
                        "ok": False, "output": "", "error": "no decompiler",
                    }) as run:
                reverse_toolkit.ida_decompile(str(sample), function=injected_name)
            script_path = Path(run.call_args.args[0][2][2:])
            script = script_path.read_text(encoding="utf-8")

        ast.parse(script)
        self.assertIn("target = \"missing\\\"\\nimport os\\nos.system", script)

    def test_retdec_persists_output_in_workspace_and_requires_a_real_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample_dir = root / "external"
            workspace = root / "workspace"
            sample_dir.mkdir()
            workspace.mkdir()
            sample = sample_dir / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)

            def write_output(command, **_kwargs):
                output_path = Path(command[command.index("-o") + 1])
                output_path.write_text("int entry(void) { return 0; }", encoding="utf-8")
                return {"ok": True, "output": "RetDec complete"}

            with mock.patch.dict(os.environ, {"INFLICTION_WORKSPACE": str(workspace)}), \
                    mock.patch.object(reverse_toolkit, "_which", return_value="C:/tools/retdec.exe"), \
                    mock.patch.object(reverse_toolkit, "_run", side_effect=write_output):
                payload = json.loads(reverse_toolkit.retdec_decompile(str(sample)))

            self.assertTrue(payload["success"], payload)
            self.assertEqual(payload["decompiled"], "int entry(void) { return 0; }")
            self.assertTrue(Path(payload["output"]).is_relative_to(workspace))
            self.assertFalse(sample.with_suffix(sample.suffix + ".c").exists())

            with mock.patch.dict(os.environ, {"INFLICTION_WORKSPACE": str(workspace)}), \
                    mock.patch.object(reverse_toolkit, "_which", return_value="C:/tools/retdec.exe"), \
                    mock.patch.object(reverse_toolkit, "_run", return_value={
                        "ok": True, "output": "RetDec complete",
                    }):
                missing = json.loads(reverse_toolkit.retdec_decompile(str(sample)))
        self.assertFalse(missing["success"], missing)

    def test_status_exposes_installed_binary_analysis_modules(self):
        with mock.patch.object(reverse_toolkit, "_py_module", side_effect=lambda name: {
            "available": True, "module": name,
        }), mock.patch.object(reverse_toolkit, "_analysis_tool", return_value=None), \
                mock.patch.object(reverse_toolkit, "_which", return_value=None), \
                mock.patch.object(reverse_toolkit, "_dotnet_library_status", return_value={"available": False}):
            payload = json.loads(reverse_toolkit.status())

        available_modules = payload["tools"]["binary_analysis_modules"]
        self.assertTrue({
            "angr", "pyvex", "unicorn", "z3", "capstone", "keystone",
            "pythonnet", "clr_loader",
        }.issubset(available_modules))
        self.assertTrue(all(item["available"] for item in available_modules.values()))

    def test_bundled_runtime_check_reports_all_required_analysis_components(self):
        module_names = {
            "angr", "pyvex", "lief", "pefile", "pythonnet", "clr_loader",
            "unicorn", "z3", "capstone", "keystone",
        }
        with mock.patch.object(reverse_toolkit, "_py_module", side_effect=lambda name: {
            "available": name in module_names, "module": name,
        }), mock.patch.object(
            reverse_toolkit, "_analysis_tool", side_effect=lambda *names: "C:/vendor/" + names[0],
        ), mock.patch.object(
            reverse_toolkit, "_dotnet_library_status", return_value={"available": True},
        ):
            payload = json.loads(reverse_toolkit.bundled_runtime_check())

        self.assertTrue(payload["success"], payload)
        self.assertEqual(payload["missing"], [])
        self.assertIn("floss", payload["checks"]["binaries"])
        self.assertIn("ilspycmd", payload["checks"]["binaries"])
        self.assertIn("asmresolver", payload["checks"]["dotnet"])

    def test_bundled_runtime_check_fails_for_missing_module_or_binary(self):
        with mock.patch.object(reverse_toolkit, "_py_module", side_effect=lambda name: {
            "available": name != "angr", "module": name,
        }), mock.patch.object(
            reverse_toolkit, "_analysis_tool", side_effect=lambda *names: None,
        ), mock.patch.object(
            reverse_toolkit, "_dotnet_library_status", return_value={"available": True},
        ):
            payload = json.loads(reverse_toolkit.bundled_runtime_check())

        self.assertFalse(payload["success"], payload)
        self.assertIn("angr", payload["missing"])
        self.assertIn("floss", payload["missing"])
        self.assertIn("capa", payload["missing"])
        self.assertIn("ilspycmd", payload["missing"])

    def test_wasm_inspect_uses_wabt_and_returns_bounded_structural_output(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "module.wasm"
            sample.write_bytes(b"\x00asm\x01\x00\x00\x00")
            with mock.patch.object(reverse_toolkit, "_which", return_value="C:/tools/wasm-objdump.exe"):
                with mock.patch.object(reverse_toolkit, "_run", return_value={
                    "ok": True, "returncode": 0, "output": "module header\nImport[1]:\n - func[0] sig=0 <env.log>", "cmd": [],
                }) as run:
                    payload = json.loads(reverse_toolkit.run_reverse_toolkit("wasm_inspect", str(sample)))

        self.assertTrue(payload["success"], payload)
        self.assertIn("env.log", payload["output"])
        self.assertIn("-x", run.call_args.args[0])
        self.assertIn("-d", run.call_args.args[0])

    def test_wasm_report_selects_the_real_wasm_adapter(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "module.wasm"
            sample.write_bytes(b"\x00asm\x01\x00\x00\x00")
            status = {"tools": {"wasm_tools": {"wasm_objdump": "C:/tools/wasm-objdump.exe"}}}
            with mock.patch.object(reverse_toolkit, "status", return_value=json.dumps(status)):
                with mock.patch.object(reverse_toolkit, "_which", return_value="C:/tools/wasm-objdump.exe"):
                    with mock.patch.object(reverse_toolkit, "_run", return_value={"ok": True, "output": "WASM module"}):
                        payload = json.loads(reverse_toolkit.analysis_report(str(sample)))

        self.assertEqual(payload["selected"], ["wasm_inspect"])
        self.assertTrue(payload["results"]["wasm_inspect"]["success"])
    def test_tool_schema_and_wrapper_expose_archive_inventory_limit(self):
        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item.get("function", {}).get("name") == "reverse_toolkit")
        self.assertIn("archive_inventory", schema["parameters"]["properties"]["action"]["enum"])
        self.assertIn("max_entries", schema["parameters"]["properties"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "bundle.zip"
            with zipfile.ZipFile(sample, "w") as archive:
                archive.writestr("a.txt", "a")
                archive.writestr("b.txt", "b")
            payload = json.loads(reverse_toolkit_tool(
                Workspace(str(root)), action="archive_inventory",
                path="bundle.zip", max_entries=1,
            ))

        self.assertTrue(payload["success"], payload)
        self.assertTrue(payload["truncated"])

    def test_gguf_is_detected_and_report_routes_to_header_inspector(self):
        from tests.test_gguf_inspector import _sample_gguf
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "custom.gguf"
            sample.write_bytes(_sample_gguf())
            workflow = json.loads(reverse_toolkit.select_workflow(str(sample)))
            report = json.loads(reverse_toolkit.analysis_report(str(sample)))

        self.assertEqual(workflow["file_type"], "gguf_model")
        self.assertIn("gguf_inspect", [item["tool"] for item in workflow["recommended_steps"]])
        self.assertEqual(report["selected"], ["gguf_inspect"])
        self.assertTrue(report["results"]["gguf_inspect"]["success"])

    def test_gguf_inspect_is_exposed_by_reverse_toolkit_schema(self):
        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item.get("function", {}).get("name") == "reverse_toolkit")
        self.assertIn("gguf_inspect", schema["parameters"]["properties"]["action"]["enum"])
    def test_archive_inventory_lists_zip_entries_and_classifies_child_content(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "bundle.zip"
            with zipfile.ZipFile(sample, "w") as archive:
                archive.writestr("readme.txt", "hello world")
                archive.writestr("module.wasm", b"\x00asm\x01\x00\x00\x00")
            result = json.loads(reverse_toolkit.run_reverse_toolkit("archive_inventory", str(sample)))

        self.assertTrue(result["success"], result)
        self.assertEqual(result["entry_count"], 2)
        wasm = next(entry for entry in result["entries"] if entry["name"] == "module.wasm")
        self.assertEqual(wasm["file_type"], "webassembly")

    def test_sqlite_inspection_uses_readonly_connection_and_reports_schema(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.db"
            connection = sqlite3.connect(sample)
            try:
                connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
            finally:
                connection.close()
            result = json.loads(reverse_toolkit.run_reverse_toolkit("sqlite_inspect", str(sample)))

        self.assertTrue(result["success"], result)
        self.assertEqual(result["tables"][0]["name"], "items")
        self.assertEqual(result["integrity_check"], "ok")

    def test_tika_extract_uses_documented_cli_and_reports_bounded_text(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "report.pdf"
            sample.write_bytes(b"%PDF-1.7\nfixture")
            jar = Path(td) / "tika-app.jar"
            jar.write_bytes(b"jar")
            with mock.patch.object(reverse_toolkit, "_which", side_effect=lambda *n: "C:/Java/java.exe" if n[0] == "java" else None):
                with mock.patch.object(reverse_toolkit, "_tika_app_jar", return_value=str(jar)):
                    with mock.patch.object(reverse_toolkit, "_run", return_value={
                        "ok": True, "returncode": 0, "output": "extracted text", "cmd": [],
                    }) as run:
                        result = json.loads(reverse_toolkit.run_reverse_toolkit("tika_extract", str(sample)))

        self.assertTrue(result["success"], result)
        self.assertEqual(result["text"], "extracted text")
        self.assertIn("--text", run.call_args.args[0])
    def test_external_tool_timeout_terminates_owned_process_tree_and_keeps_partial_output(self):
        process = mock.Mock()
        process.communicate.side_effect = [
            subprocess.TimeoutExpired(["slow-tool"], 1, output="partial"),
            ("partial", "stopped"),
        ]
        process.returncode = -15
        with mock.patch.object(reverse_toolkit.subprocess, "Popen", return_value=process):
            with mock.patch.object(reverse_toolkit, "terminate_process_tree", return_value=True) as terminate:
                result = reverse_toolkit._run(["slow-tool"], timeout=1)

        terminate.assert_called_once_with(process)
        self.assertFalse(result["ok"])
        self.assertTrue(result["timed_out"])
        self.assertIn("partial", result["output"])
        self.assertIn("Timeout", result["error"])

    def test_select_workflow_routes_elf_by_content_even_with_wrong_extension(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"\x7fELF" + b"\x02\x01\x01" + b"\x00" * 64)
            status = {"tools": {
                "ghidra_decompile": {"analyzeHeadless": "C:/ghidra/analyzeHeadless.bat"},
                "floss_capa": {"floss": "C:/tools/floss.exe", "capa": "C:/tools/capa.exe"},
                "strings": {"available": True},
            }}
            with mock.patch.object(reverse_toolkit, "status", return_value=json.dumps(status)):
                payload = json.loads(reverse_toolkit.select_workflow(str(sample)))

        self.assertTrue(payload["success"], payload)
        self.assertEqual(payload["file_type"], "elf")
        self.assertEqual(payload["family"], "native_executable")
        self.assertTrue(payload["extension_mismatch"])
        self.assertIn("ghidra_decompile", [item["tool"] for item in payload["recommended_steps"]])

    def test_select_workflow_routes_common_non_executable_formats_to_family_tools(self):
        samples = [
            ("sample.apk", b"PK\x03\x04" + b"\x00" * 32, "zip_archive", "archive"),
            ("sample.wasm", b"\x00asm\x01\x00\x00\x00", "webassembly", "wasm"),
            ("sample.pdf", b"%PDF-1.7\n", "pdf", "document"),
            ("sample.png", b"\x89PNG\r\n\x1a\n", "png_image", "media"),
        ]
        with tempfile.TemporaryDirectory() as td:
            status = {"tools": {
                "archive_tools": {"7z": "C:/tools/7z.exe"},
                "jadx": {"jadx": "C:/tools/jadx.bat"},
                "wasm_tools": {"wasm_objdump": "C:/tools/wasm-objdump.exe"},
                "tika": {"tika": "C:/tools/tika.exe"},
            }}
            with mock.patch.object(reverse_toolkit, "status", return_value=json.dumps(status)):
                for name, data, expected_type, expected_family in samples:
                    sample = Path(td) / name
                    sample.write_bytes(data)
                    with self.subTest(name=name):
                        payload = json.loads(reverse_toolkit.select_workflow(str(sample)))
                        self.assertTrue(payload["success"], payload)
                        self.assertEqual(payload["file_type"], expected_type)
                        self.assertEqual(payload["family"], expected_family)

    def test_select_workflow_unknown_binary_returns_explicit_fallback_not_false_format(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "mystery.dll"
            sample.write_bytes(b"\x01\x9a\x03\xfe" * 32)
            with mock.patch.object(reverse_toolkit, "status", return_value='{"tools": {}}'):
                payload = json.loads(reverse_toolkit.select_workflow(str(sample)))

        self.assertTrue(payload["success"], payload)
        self.assertEqual(payload["file_type"], "unknown_binary")
        self.assertEqual(payload["family"], "unknown")
        self.assertTrue(payload["fallback_steps"])
        self.assertIn("kein beleg", " ".join(payload["limitations"]).casefold())

    def test_select_workflow_checks_zip_container_members_for_apk_and_office(self):
        with tempfile.TemporaryDirectory() as td:
            apk = Path(td) / "bundle.data"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("AndroidManifest.xml", b"manifest")
                archive.writestr("classes.dex", b"dex")
            docx = Path(td) / "report.zip"
            with zipfile.ZipFile(docx, "w") as archive:
                archive.writestr("[Content_Types].xml", b"types")
                archive.writestr("word/document.xml", b"document")
            with mock.patch.object(reverse_toolkit, "status", return_value='{"tools": {}}'):
                apk_result = json.loads(reverse_toolkit.select_workflow(str(apk)))
                docx_result = json.loads(reverse_toolkit.select_workflow(str(docx)))

        self.assertEqual(apk_result["file_type"], "android_apk")
        self.assertEqual(apk_result["family"], "android_package")
        self.assertEqual(docx_result["file_type"], "office_openxml")
        self.assertEqual(docx_result["family"], "document")

    def test_select_workflow_routes_managed_pe_using_clr_directory_and_available_tools(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            pe = SimpleNamespace(
                FILE_HEADER=SimpleNamespace(Machine=0x8664),
                OPTIONAL_HEADER=SimpleNamespace(DATA_DIRECTORY=[
                    SimpleNamespace(VirtualAddress=0, Size=0) for _ in range(14)
                ] + [SimpleNamespace(VirtualAddress=0x2000, Size=0x80)]),
                close=lambda: None,
            )
            fake_pefile = SimpleNamespace(PE=lambda *_args, **_kwargs: pe)
            status = {
                "tools": {
                    "lief_pefile": {"pefile": {"available": True}},
                    "dnlib_asmresolver": {"dnlib": {"available": True}},
                    "de4dotex": {"de4dotex": "C:/tools/de4dotex.exe"},
                    "ilspycmd": {"ilspycmd": "C:/tools/ilspycmd.exe"},
                    "ghidra_decompile": {"analyzeHeadless": None},
                },
            }
            with _patch_import_modules({"pefile": fake_pefile}):
                with mock.patch.object(reverse_toolkit, "status", return_value=json.dumps(status)):
                    payload = json.loads(reverse_toolkit.select_workflow(str(sample)))

        self.assertTrue(payload["success"], payload)
        self.assertEqual(payload["file_type"], "managed_pe")
        self.assertEqual(payload["architecture"], "x64")
        self.assertEqual(payload["clr_directory"], {"present": True, "rva": "0x2000", "size": 128})
        self.assertEqual(
            [item["tool"] for item in payload["recommended_steps"]],
            ["dnlib_asmresolver", "de4dotex_detect", "de4dotex", "ilspycmd"],
        )
        self.assertTrue(all(item["available"] for item in payload["recommended_steps"]))

    def test_select_workflow_never_recommends_dotnet_decompilers_without_clr_header(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "native.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            pe = SimpleNamespace(
                FILE_HEADER=SimpleNamespace(Machine=0x8664),
                OPTIONAL_HEADER=SimpleNamespace(DATA_DIRECTORY=[
                    SimpleNamespace(VirtualAddress=0, Size=0) for _ in range(15)
                ]),
                close=lambda: None,
            )
            fake_pefile = SimpleNamespace(PE=lambda *_args, **_kwargs: pe)
            status = {"tools": {
                "lief_pefile": {"pefile": {"available": True}},
                "ilspycmd": {"ilspycmd": "C:/tools/ilspycmd.exe"},
                "de4dotex": {"de4dotex": "C:/tools/de4dotex.exe"},
                "ghidra_decompile": {"analyzeHeadless": "C:/ghidra/analyzeHeadless.bat"},
                "floss_capa": {"floss": "C:/tools/floss.exe", "capa": "C:/tools/capa.exe"},
            }}
            with _patch_import_modules({"pefile": fake_pefile}):
                with mock.patch.object(reverse_toolkit, "status", return_value=json.dumps(status)):
                    payload = json.loads(reverse_toolkit.select_workflow(str(sample)))

        self.assertEqual(payload["file_type"], "native_pe")
        self.assertNotIn("ilspycmd", [item["tool"] for item in payload["recommended_steps"]])
        self.assertNotIn("de4dotex", [item["tool"] for item in payload["recommended_steps"]])
        self.assertIn("ghidra_decompile", [item["tool"] for item in payload["recommended_steps"]])

    def test_select_workflow_falls_back_to_lief_when_pefile_is_unavailable(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "native.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            fake_pefile = SimpleNamespace(PE=lambda *_args, **_kwargs: (_ for _ in ()).throw(ImportError("pefile absent")))
            directory_type = SimpleNamespace(CLR_RUNTIME_HEADER=14)
            fake_lief = SimpleNamespace(
                PE=SimpleNamespace(
                    parse=lambda _path: SimpleNamespace(
                        header=SimpleNamespace(machine=0x8664),
                        data_directory=lambda _kind: SimpleNamespace(rva=0, size=0),
                    ),
                    DataDirectory=SimpleNamespace(TYPES=directory_type),
                ),
            )
            with _patch_import_modules({"pefile": fake_pefile, "lief": fake_lief}):
                with mock.patch.object(reverse_toolkit, "status", return_value='{"tools": {}}'):
                    payload = json.loads(reverse_toolkit.select_workflow(str(sample)))

        self.assertEqual(payload["file_type"], "native_pe")
        self.assertEqual(payload["evidence"][0]["parser"], "lief")

    def test_select_workflow_keeps_malformed_mz_as_unconfirmed_candidate_with_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "damaged.exe"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            fake_pefile = SimpleNamespace(PE=lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad header")))
            fake_lief = SimpleNamespace(PE=SimpleNamespace(parse=lambda _p: None))
            status = {"tools": {
                "ghidra_decompile": {"analyzeHeadless": "C:/ghidra/analyzeHeadless.bat"},
            }}
            with _patch_import_modules({"pefile": fake_pefile, "lief": fake_lief}):
                with mock.patch.object(reverse_toolkit, "status", return_value=json.dumps(status)):
                    payload = json.loads(reverse_toolkit.select_workflow(str(sample)))

        self.assertTrue(payload["success"], payload)
        self.assertEqual(payload["file_type"], "pe_candidate_unparsed")
        self.assertEqual(payload["family"], "native_executable")
        self.assertIn("ghidra_decompile", [item["tool"] for item in payload["fallback_steps"]])
        self.assertEqual(payload["confidence"]["level"], "low")

    def test_de4dot_detection_uses_detect_only_switch(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "managed.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            with mock.patch.object(reverse_toolkit, "_which", return_value="C:/tools/de4dot.exe"):
                with mock.patch.object(reverse_toolkit, "_run", return_value={
                    "ok": True, "returncode": 0, "output": "Detected ConfuserEx", "cmd": [],
                }) as run:
                    payload = json.loads(reverse_toolkit.de4dotex_detect(str(sample)))

        self.assertTrue(payload["success"], payload)
        self.assertEqual(payload["action"], "de4dotex_detect")
        self.assertEqual(run.call_args.args[0][1], "-d")

    def test_analysis_tool_resolves_bundled_windows_standalone(self):
        with tempfile.TemporaryDirectory() as td:
            binary = Path(td) / "floss.exe"
            binary.write_bytes(b"standalone")
            with mock.patch.object(reverse_toolkit, "_which", return_value=None):
                with mock.patch.object(reverse_toolkit, "_analysis_tool_dirs", return_value=[Path(td)]):
                    resolved = reverse_toolkit._analysis_tool("floss", "floss.exe")

        self.assertEqual(resolved, str(binary))

    def test_bundled_analysis_tool_takes_priority_over_path_override(self):
        with tempfile.TemporaryDirectory() as td:
            binary = Path(td) / "floss.exe"
            binary.write_bytes(b"bundled")
            with mock.patch.object(reverse_toolkit, "_which", return_value="C:/global/floss.exe"):
                with mock.patch.object(reverse_toolkit, "_analysis_tool_dirs", return_value=[Path(td)]):
                    resolved = reverse_toolkit._analysis_tool("floss.exe")

        self.assertEqual(resolved, str(binary))

    def test_floss_capa_status_reports_bundled_tools(self):
        with tempfile.TemporaryDirectory() as td:
            floss = Path(td) / "floss.exe"
            capa = Path(td) / "capa.exe"
            floss.write_bytes(b"floss")
            capa.write_bytes(b"capa")
            with mock.patch.object(reverse_toolkit, "_which", return_value=None):
                with mock.patch.object(reverse_toolkit, "_analysis_tool_dirs", return_value=[Path(td)]):
                    payload = json.loads(reverse_toolkit.status())

        self.assertEqual(payload["tools"]["floss_capa"]["floss"], str(floss))
        self.assertEqual(payload["tools"]["floss_capa"]["capa"], str(capa))

    def test_ilspy_status_uses_bundled_native_executable(self):
        with mock.patch.object(reverse_toolkit, "_analysis_tool", side_effect=lambda *names: (
            "C:/tools/ilspycmd.exe" if "ilspycmd.exe" in names else None
        )), mock.patch.object(reverse_toolkit, "_which", return_value=None):
            payload = json.loads(reverse_toolkit.status())

        self.assertEqual(payload["tools"]["ilspycmd"]["ilspycmd"], "C:/tools/ilspycmd.exe")

    def test_internal_strings_action_finds_ascii_and_utf16_matches(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.bin"
            sample.write_bytes(
                b"\x00Display protection active\x00\x00"
                + "Windows protection policy".encode("utf-16le")
            )

            payload = json.loads(reverse_toolkit.run_reverse_toolkit(
                "strings", path=str(sample), pattern="protection", limit=10,
            ))

        self.assertTrue(payload["success"], payload)
        self.assertEqual(payload["action"], "strings")
        self.assertEqual(payload["total"], 2)
        self.assertEqual(
            [item["value"] for item in payload["strings"]],
            ["Display protection active", "Windows protection policy"],
        )

    def test_strings_scan_maps_large_files_and_reports_bounded_truncation(self):
        import mmap

        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "large.bin"
            sample.write_bytes(b"FIRST printable string\x00SECOND printable string\x00THIRD printable string")
            with mock.patch.object(reverse_toolkit, "MAX_UNIQUE_STRING_SCAN", 2):
                with mock.patch.object(reverse_toolkit.mmap, "mmap", wraps=mmap.mmap) as mapped:
                    payload = json.loads(reverse_toolkit.run_reverse_toolkit(
                        "strings", path=str(sample), limit=10,
                    ))

        self.assertEqual(payload["action"], "strings")
        self.assertTrue(payload["success"], payload)
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["total"], 2)
        self.assertEqual(len(payload["strings"]), 2)
        mapped.assert_called_once()

    def test_strings_scan_finds_matches_near_end_of_large_file(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "large.bin"
            with sample.open("wb") as handle:
                handle.truncate(6 * 1024 * 1024)
                handle.seek(-64, os.SEEK_END)
                handle.write(b"LateBoundaryStringForInfliction\x00")

            payload = json.loads(reverse_toolkit.run_reverse_toolkit(
                "strings", path=str(sample), pattern="lateboundary",
            ))

        self.assertTrue(payload["success"], payload)
        self.assertGreater(payload["evidence"][0]["bytes_scanned"], 5 * 1024 * 1024)
        self.assertEqual(payload["strings"][0]["value"], "LateBoundaryStringForInfliction")

    def test_ghidra_install_is_discovered_from_versioned_drive_folder(self):
        with tempfile.TemporaryDirectory() as td:
            drive = Path(td)
            headless = drive / "ghidra_12.2_PUBLIC" / "support" / "analyzeHeadless.bat"
            headless.parent.mkdir(parents=True)
            headless.write_text("@echo off\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(reverse_toolkit, "_which", return_value=None):
                    with mock.patch.object(
                        reverse_toolkit, "_ghidra_search_roots", return_value=[drive],
                        create=True,
                    ):
                        install = reverse_toolkit._find_ghidra_install()

        self.assertEqual(install, headless.parent.parent)

    def test_workspace_reads_bounded_chunks_from_large_text_artifacts(self):
        from tools import Workspace

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            artifact = root / "decompiled.c"
            artifact.write_text(
                "header\n" + ("x" * 7_100_000) + "\nfunction_target();\n",
                encoding="utf-8",
            )
            self.assertGreater(artifact.stat().st_size, 5 * 1024 * 1024)
            output = Workspace(root).read_file("decompiled.c", offset=3, limit=1)

        self.assertIn("Zeilen 3-3", output)
        self.assertIn("function_target();", output)

    def test_workspace_read_chunk_stays_inside_agent_tool_result_budget(self):
        from tools import MAX_TOOL_RESULT, Workspace

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            artifact = root / "decompiled.c"
            artifact.write_text("line\n" * 2000, encoding="utf-8")
            output = Workspace(root).read_file("decompiled.c", offset=1, limit=2000)

        self.assertLessEqual(len(output), MAX_TOOL_RESULT)
        self.assertIn("Ausschnitt wegen Ausgabelimit gekuerzt", output)
        self.assertRegex(output, r"Zeilen 1-\d+ von 2000")

    def test_workspace_reads_large_single_line_files_by_character_range(self):
        from tools import Workspace

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            artifact = root / "minified.json"
            artifact.write_text('{"payload":"' + ("x" * 25_000) + '"}', encoding="utf-8")
            expected = artifact.read_text(encoding="utf-8")[:12_000]
            ws = Workspace(root)
            first = json.loads(ws.read_file(
                "minified.json", char_offset=0, char_limit=6000,
            ))
            second = json.loads(ws.read_file(
                "minified.json", char_offset=first["next_char_offset"], char_limit=6000,
            ))

        self.assertEqual(first["char_offset"], 0)
        self.assertTrue(first["more"])
        self.assertEqual(second["char_offset"], first["next_char_offset"])
        self.assertNotEqual(first["content"], second["content"])
        self.assertEqual(first["content"] + second["content"], expected)

    def test_clipped_single_line_read_advertises_character_pagination(self):
        from tools import Workspace

        with tempfile.TemporaryDirectory() as td:
            artifact = Path(td, "minified.json")
            artifact.write_text("x" * 25_000, encoding="utf-8")
            output = Workspace(td).read_file("minified.json", offset=1, limit=20)

        self.assertIn("Einzeilige Datei", output)
        self.assertIn("char_offset=512", output)
        self.assertLess(len(output), 1000)

    def test_python_module_status_does_not_import_heavy_analysis_runtime(self):
        real_import = __import__

        def reject_angr_import(name, *args, **kwargs):
            if name == "angr":
                raise AssertionError("angr imported during status check")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=reject_angr_import):
            result = reverse_toolkit._py_module("angr")

        self.assertTrue(result["available"], result)
        self.assertEqual(result["module"], "angr")
        self.assertEqual(result["version"], "10.0.7")

    def test_status_reports_known_tools(self):
        payload = json.loads(reverse_toolkit.status())
        self.assertTrue(payload["success"])
        self.assertEqual(payload["action"], "status")
        self.assertIn("tools", payload)
        self.assertIn("ghidra_decompile", payload["tools"])

    def test_dnlib_and_asmresolver_parse_managed_dotnet_assembly(self):
        from pathlib import Path
        import subprocess

        dotnet = reverse_toolkit._which("dotnet", "dotnet.exe")
        self.assertIsNotNone(dotnet, ".NET runtime is required for this integration test")
        runtimes = subprocess.run(
            [dotnet, "--list-runtimes"], capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        runtime_entries = [
            (Path(line.split(" [", 1)[1].rstrip("]")), line.split()[1])
            for line in runtimes if line.startswith("Microsoft.NETCore.App ")
        ]
        self.assertTrue(runtime_entries, ".NET runtime directory was not reported")
        runtime_root, version = runtime_entries[-1]
        assemblies = [runtime_root / version / "System.Console.dll"]
        self.assertTrue(assemblies, "System.Console.dll was not found in the installed runtime")

        payload = json.loads(reverse_toolkit.dnlib_asmresolver(str(assemblies[0])))

        self.assertTrue(payload["success"], payload)
        self.assertGreater(payload["dnlib"]["types_count"], 0)
        self.assertTrue(payload["dnlib"]["module"])
        self.assertTrue(payload["asmresolver"]["types_sample"])
        self.assertTrue(payload["asmresolver"]["name"])

    def test_dnlib_exports_complete_method_inventory_with_paging(self):
        from pathlib import Path
        import subprocess

        dotnet = reverse_toolkit._which("dotnet", "dotnet.exe")
        self.assertIsNotNone(dotnet, ".NET runtime is required for this integration test")
        runtimes = subprocess.run(
            [dotnet, "--list-runtimes"], capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        runtime_root, version = next(
            (Path(line.split(" [", 1)[1].rstrip("]")), line.split()[1])
            for line in runtimes if line.startswith("Microsoft.NETCore.App ")
        )
        target = runtime_root / version / "System.Console.dll"
        with tempfile.TemporaryDirectory() as td:
            first = json.loads(reverse_toolkit.run_reverse_toolkit(
                action="dnlib_asmresolver", path=str(target),
                output_dir=td, offset=0, limit=1,
            ))
            manifest = json.loads(Path(first["methods_manifest"]).read_text(encoding="utf-8"))
            second = json.loads(reverse_toolkit.run_reverse_toolkit(
                action="dnlib_asmresolver", path=str(target),
                output_dir=td, offset=first["methods_next_offset"], limit=1,
            ))

        self.assertTrue(first["success"], first)
        self.assertGreater(first["methods_total"], 1)
        self.assertEqual(len(first["methods"]), 1)
        self.assertTrue(first["methods_more"])
        self.assertEqual(len(second["methods"]), 1)
        self.assertNotEqual(first["methods"][0]["metadata_token"], second["methods"][0]["metadata_token"])
        self.assertEqual(manifest["methods_total"], first["methods_total"])
        self.assertEqual(len(manifest["methods"]), first["methods_total"])

    def test_angr_status_matches_angr_ten_dependencies(self):
        payload = json.loads(reverse_toolkit.status())
        components = payload["tools"]["angr_z3"]

        self.assertEqual(set(components), {"angr", "z3"})


    def test_missing_file_returns_controlled_error(self):
        payload = json.loads(reverse_toolkit.run_reverse_toolkit("lief_pefile", path="Z:/does-not-exist.bin"))
        self.assertFalse(payload["success"])
        self.assertIn("nicht gefunden", payload["error"].lower())

    def test_lief_pefile_reports_export_names_ordinals_and_forwarders(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            fake_pe = SimpleNamespace(
                OPTIONAL_HEADER=SimpleNamespace(DATA_DIRECTORY=[None] * 4 + [
                    SimpleNamespace(VirtualAddress=1, Size=32),
                ], AddressOfEntryPoint=0x1000, ImageBase=0x180000000,
                   Subsystem=2),
                FILE_HEADER=SimpleNamespace(Machine=0x8664, TimeDateStamp=123),
                sections=[], DIRECTORY_ENTRY_IMPORT=[],
                DIRECTORY_ENTRY_EXPORT=SimpleNamespace(symbols=[
                    SimpleNamespace(name=b"VerQueryValueA", ordinal=1,
                                    address=0x1234, forwarder=None),
                    SimpleNamespace(name=b"VerQueryValueW", ordinal=2,
                                    address=0x5678, forwarder=b"api-ms-win-core-version.VerQueryValueW"),
                ]),
                close=lambda: None,
            )
            fake_module = SimpleNamespace(PE=lambda *_args, **_kwargs: fake_pe)
            with _patch_import_modules({"pefile": fake_module}):
                payload = json.loads(reverse_toolkit.run_reverse_toolkit(
                    action="lief_pefile", path=str(sample), export_offset=1,
                    export_limit=1,
                ))

        self.assertTrue(payload["success"])
        self.assertEqual(payload["pefile"]["machine"], "0x8664")
        self.assertEqual(payload["pefile"]["timestamp"], 123)
        self.assertEqual(payload["pefile"]["entrypoint"], "0x1000")
        self.assertEqual(payload["pefile"]["image_base"], "0x180000000")
        self.assertEqual(payload["pefile"]["subsystem"], 2)
        self.assertEqual(payload["pefile"]["export_count"], 2)
        self.assertEqual(payload["pefile"]["exports"][0]["name"], "VerQueryValueW")
        self.assertEqual(payload["pefile"]["export_offset"], 1)
        self.assertEqual(payload["pefile"]["exports_next_offset"], 2)
        self.assertFalse(payload["pefile"]["exports_more"])
        self.assertEqual(payload["pefile"]["exports"][0]["forwarder"],
                         "api-ms-win-core-version.VerQueryValueW")

    def test_lief_parser_exposes_paginated_symbols_for_non_pe_native_binaries(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "libsample.so"
            sample.write_bytes(b"\x7fELF" + b"\x00" * 64)
            functions = [
                SimpleNamespace(name=f"fn_{index}", address=0x1000 + index * 16, size=12)
                for index in range(3)
            ]
            sections = [
                SimpleNamespace(
                    name=f".section{index}", size=64 + index,
                    entropy=2.0, virtual_address=0x2000 + index * 64,
                    offset=0x400 + index * 64, flags=frozenset({"ALLOC", "EXECINSTR"}),
                )
                for index in range(2)
            ]
            binary = SimpleNamespace(
                format="ELF", header=SimpleNamespace(
                    machine_type="X86_64", file_type="DYN",
                ), entrypoint=0x1000, sections=sections,
                imports=[], libraries=["libc.so.6"],
                imported_functions=functions,
                exported_functions=functions,
                symbols=[SimpleNamespace(
                    name=f"symbol_{index}", value=0x3000 + index * 8,
                    size=8, type="FUNC", imported=index == 0,
                    exported=index == 1, is_function=True,
                ) for index in range(3)],
            )
            with _patch_import_modules({
                "pefile": SimpleNamespace(PE=lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("not PE"))),
                "lief": SimpleNamespace(parse=lambda *_args, **_kwargs: binary),
            }):
                payload = json.loads(reverse_toolkit.run_reverse_toolkit(
                    action="lief_binary", path=str(sample),
                    import_symbol_offset=1, import_symbol_limit=1,
                    export_offset=1, export_limit=1, symbol_offset=1, symbol_limit=1,
                ))

        self.assertTrue(payload["success"], payload)
        lief = payload["lief"]
        self.assertEqual(lief["format"], "ELF")
        self.assertEqual(lief["architecture"], "X86_64")
        self.assertEqual(lief["file_type"], "DYN")
        self.assertEqual(lief["entrypoint"], "0x1000")
        self.assertEqual(lief["libraries"], ["libc.so.6"])
        self.assertEqual(lief["imported_function_count"], 3)
        self.assertEqual(lief["imported_functions"][0]["name"], "fn_1")
        self.assertEqual(lief["imported_functions_next_offset"], 2)
        self.assertTrue(lief["imported_functions_more"])
        self.assertEqual(lief["exported_functions"][0]["name"], "fn_1")
        self.assertEqual(lief["exported_functions_next_offset"], 2)
        self.assertTrue(lief["exported_functions_more"])
        self.assertEqual(lief["sections"][0]["virtual_address"], "0x2000")
        self.assertEqual(lief["symbol_count"], 3)
        self.assertEqual(lief["symbols"][0]["name"], "symbol_1")
        self.assertEqual(lief["symbols"][0]["value"], "0x3008")
        self.assertEqual(lief["symbols_next_offset"], 2)
        self.assertTrue(lief["symbols_more"])

    @unittest.skipUnless(shutil.which("clang"), "clang is unavailable")
    def test_macho_universal_binary_routes_and_selects_each_slice(self):
        try:
            import lief
        except ImportError:
            self.skipTest("LIEF is unavailable")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "universal.c"
            source.write_text("int exported_fn(int value) { return value + 1; }\n", encoding="utf-8")
            binaries = []
            for target, filename in (
                ("x86_64-apple-darwin", "x86_64.o"),
                ("arm64-apple-darwin", "arm64.o"),
            ):
                output = root / filename
                compiled = subprocess.run(
                    [shutil.which("clang"), "-target", target, "-c", str(source), "-o", str(output)],
                    capture_output=True, text=True, check=False,
                )
                if compiled.returncode:
                    self.skipTest(f"clang target unavailable: {target}: {compiled.stderr[-300:]}")
                binary = lief.parse(str(output))
                if binary is None:
                    self.fail(f"LIEF could not parse compiled {target} object")
                binaries.append(binary)
            fat = lief.MachO.FatBinary.create(binaries)
            if fat is None:
                self.fail("LIEF could not create a universal Mach-O fixture")
            sample = root / "universal.dylib"
            fat.write(sample)

            workflow = json.loads(reverse_toolkit.select_workflow(str(sample)))
            first = json.loads(reverse_toolkit.run_reverse_toolkit(
                "lief_binary", str(sample), slice_index=0,
            ))
            second = json.loads(reverse_toolkit.run_reverse_toolkit(
                "lief_binary", str(sample), slice_index=1,
            ))

        self.assertEqual(workflow["file_type"], "mach_o_fat")
        self.assertTrue(first["success"], first)
        self.assertTrue(second["success"], second)
        self.assertEqual(first["lief"]["slice_count"], 2)
        self.assertEqual(first["lief"]["slice_index"], 0)
        self.assertEqual(second["lief"]["slice_index"], 1)
        self.assertEqual(
            {item["architecture"] for item in first["lief"]["slices"]},
            {"X86_64", "ARM64"},
        )
        self.assertGreater(first["lief"]["section_count"], 0)
        self.assertGreater(second["lief"]["section_count"], 0)
        self.assertEqual(first["lief"]["architecture"], "X86_64")
        self.assertEqual(second["lief"]["architecture"], "ARM64")

    def test_lief_pefile_paginates_all_sections_and_import_libraries(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            sections = [
                SimpleNamespace(
                    Name=f".s{index}".encode().ljust(8, b"\x00"),
                    Misc_VirtualSize=100 + index, SizeOfRawData=80 + index,
                    VirtualAddress=0x1000 * (index + 1),
                    get_entropy=lambda: 1.5,
                )
                for index in range(3)
            ]
            imports = [
                SimpleNamespace(
                    dll=f"lib{index}.dll".encode(),
                    imports=[SimpleNamespace(
                        name=f"Function{index}_{function}".encode(),
                        ordinal=function + 1,
                        address=0x2000 + index * 16 + function,
                    ) for function in range(2)],
                )
                for index in range(3)
            ]
            fake_pe = SimpleNamespace(
                OPTIONAL_HEADER=SimpleNamespace(DATA_DIRECTORY=[None] * 4 + [
                    SimpleNamespace(VirtualAddress=0, Size=0),
                ],
                    AddressOfEntryPoint=0x1000, ImageBase=0x180000000, Subsystem=2),
                FILE_HEADER=SimpleNamespace(Machine=0x8664, TimeDateStamp=123),
                sections=sections, DIRECTORY_ENTRY_IMPORT=imports,
                DIRECTORY_ENTRY_EXPORT=None, close=lambda: None,
            )
            fake_lief = SimpleNamespace(parse=lambda *_args, **_kwargs: None)
            with _patch_import_modules({
                "pefile": SimpleNamespace(PE=lambda *_a, **_k: fake_pe),
                "lief": fake_lief,
            }):
                payload = json.loads(reverse_toolkit.run_reverse_toolkit(
                    action="lief_pefile", path=str(sample),
                    section_offset=1, section_limit=1,
                    import_offset=2, import_limit=1,
                    import_symbol_offset=2, import_symbol_limit=1,
                ))
                section_pages = [json.loads(reverse_toolkit.run_reverse_toolkit(
                    action="lief_pefile", path=str(sample),
                    section_offset=offset, section_limit=1,
                ))["pefile"]["sections"] for offset in range(3)]
                symbol_pages = [json.loads(reverse_toolkit.run_reverse_toolkit(
                    action="lief_pefile", path=str(sample),
                    import_symbol_offset=offset, import_symbol_limit=2,
                ))["pefile"]["import_symbols"] for offset in (0, 2, 4)]

        self.assertTrue(payload["success"])
        pe = payload["pefile"]
        self.assertEqual(pe["section_count"], 3)
        self.assertEqual(pe["section_offset"], 1)
        self.assertEqual(pe["sections_next_offset"], 2)
        self.assertTrue(pe["sections_more"])
        self.assertEqual(pe["sections"][0]["name"], ".s1")
        self.assertEqual(pe["import_library_count"], 3)
        self.assertEqual(pe["imports_next_offset"], 3)
        self.assertFalse(pe["imports_more"])
        self.assertEqual(pe["imports"][0]["dll"], "lib2.dll")
        self.assertEqual(pe["import_symbol_count"], 6)
        self.assertEqual(pe["import_symbols_next_offset"], 3)
        self.assertTrue(pe["import_symbols_more"])
        self.assertEqual(pe["import_symbols"][0]["dll"], "lib1.dll")
        self.assertEqual(pe["import_symbols"][0]["name"], "Function1_0")
        self.assertEqual(
            [section["name"] for page in section_pages for section in page],
            [".s0", ".s1", ".s2"],
        )
        self.assertEqual(
            [symbol["name"] for page in symbol_pages for symbol in page],
            [f"Function{library}_{function}" for library in range(3) for function in range(2)],
        )

    def test_lief_pefile_schema_and_wrapper_expose_section_and_import_pagination(self):
        schema = next(
            item["function"]["parameters"]["properties"]["section_offset"]
            for item in TOOL_SCHEMAS
            if item["function"]["name"] == "reverse_toolkit"
        )
        self.assertEqual(schema["type"], "integer")
        self.assertIn("import_symbol_offset", next(
            item["function"]["parameters"]["properties"]
            for item in TOOL_SCHEMAS
            if item["function"]["name"] == "reverse_toolkit"
        ))
        self.assertIn("lief_binary", next(
            item["function"]["parameters"]["properties"]["action"]["enum"]
            for item in TOOL_SCHEMAS
            if item["function"]["name"] == "reverse_toolkit"
        ))
        self.assertIn("symbol_offset", next(
            item["function"]["parameters"]["properties"]
            for item in TOOL_SCHEMAS
            if item["function"]["name"] == "reverse_toolkit"
        ))
        self.assertIn("slice_index", next(
            item["function"]["parameters"]["properties"]
            for item in TOOL_SCHEMAS
            if item["function"]["name"] == "reverse_toolkit"
        ))
        with mock.patch("reverse_toolkit.run_reverse_toolkit", return_value='{"success":true}') as run:
            reverse_toolkit_tool(
                action="lief_pefile", path="sample.dll",
                section_offset=8, section_limit=12,
                import_offset=6, import_limit=10,
                import_symbol_offset=9, import_symbol_limit=11,
                symbol_offset=4, symbol_limit=50, slice_index=3,
            )
        self.assertEqual(run.call_args.kwargs["section_offset"], 8)
        self.assertEqual(run.call_args.kwargs["section_limit"], 12)
        self.assertEqual(run.call_args.kwargs["import_offset"], 6)
        self.assertEqual(run.call_args.kwargs["import_limit"], 10)
        self.assertEqual(run.call_args.kwargs["import_symbol_offset"], 9)
        self.assertEqual(run.call_args.kwargs["import_symbol_limit"], 11)
        self.assertEqual(run.call_args.kwargs["symbol_offset"], 4)
        self.assertEqual(run.call_args.kwargs["symbol_limit"], 50)
        self.assertEqual(run.call_args.kwargs["slice_index"], 3)

    def test_lief_pefile_tool_budget_reduces_pages_without_losing_cursors(self):
        from tools import MAX_TOOL_RESULT, _paginate_structural_binary_result

        sections = [{"name": f"section-{index}-" + "x" * 120} for index in range(100)]
        payload = {
            "success": True,
            "pefile": {
                "section_count": 100, "section_offset": 0,
                "sections_next_offset": 100, "sections_more": False,
                "sections": list(sections),
                "import_symbol_count": 100, "import_symbol_offset": 0,
                "import_symbols_next_offset": 100, "import_symbols_more": False,
                "import_symbols": list(sections),
            },
            "lief": {
                "section_count": 100, "section_offset": 0,
                "sections_next_offset": 100, "sections_more": False,
                "sections": list(sections),
                "imported_function_count": 100, "imported_function_offset": 0,
                "imported_functions_next_offset": 100, "imported_functions_more": False,
                "imported_functions": list(sections),
                "exported_function_count": 100, "exported_function_offset": 0,
                "exported_functions_next_offset": 100, "exported_functions_more": False,
                "exported_functions": list(sections),
                "symbol_count": 100, "symbol_offset": 0,
                "symbols_next_offset": 100, "symbols_more": False,
                "symbols": list(sections),
            },
        }

        encoded = _paginate_structural_binary_result(payload)
        result = json.loads(encoded)

        self.assertLessEqual(len(encoded), MAX_TOOL_RESULT - 128)
        for parser in ("pefile", "lief"):
            item = result[parser]
            self.assertEqual(item["section_count"], 100)
            self.assertEqual(item["sections_next_offset"], len(item["sections"])
                             + item["section_offset"])
            self.assertTrue(item["sections_more"])
            if parser == "pefile":
                self.assertTrue(item["import_symbols_more"])
                self.assertEqual(
                    item["import_symbols_next_offset"],
                    len(item["import_symbols"]) + item["import_symbol_offset"],
                )
            else:
                for key, offset_key, next_key in (
                    ("imported_functions", "imported_function_offset", "imported_functions_next_offset"),
                    ("exported_functions", "exported_function_offset", "exported_functions_next_offset"),
                ):
                    self.assertTrue(item[f"{key}_more"])
                    self.assertEqual(item[next_key], len(item[key]) + item[offset_key])
                self.assertTrue(item["symbols_more"])
                self.assertEqual(item["symbols_next_offset"],
                                 len(item["symbols"]) + item["symbol_offset"])

    def test_ghidra_export_address_resolver_ignores_forwarders(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            fake_pe = SimpleNamespace(
                DIRECTORY_ENTRY_EXPORT=SimpleNamespace(symbols=[
                    SimpleNamespace(name=b"VerQueryValueA", address=0x10D0, forwarder=None),
                    SimpleNamespace(name=b"VerQueryValueW", address=0x5000,
                                    forwarder=b"KERNELBASE.VerQueryValueW"),
                ]),
                close=lambda: None,
            )
            with _patch_import_modules({
                "pefile": SimpleNamespace(PE=lambda *_a, **_k: fake_pe),
            }):
                address = reverse_toolkit._pe_export_rva(str(sample), "VerQueryValueA")
                forwarded = reverse_toolkit._pe_export_rva(str(sample), "VerQueryValueW")

        self.assertEqual(address, 0x10D0)
        self.assertIsNone(forwarded)

    def test_reverse_toolkit_wrapper_forwards_export_pagination(self):
        with mock.patch("reverse_toolkit.run_reverse_toolkit", return_value='{"success":true}') as run:
            reverse_toolkit_tool(
                action="lief_pefile", path="sample.dll", export_offset=12,
                export_limit=8,
            )

        self.assertEqual(run.call_args.kwargs["export_offset"], 12)
        self.assertEqual(run.call_args.kwargs["export_limit"], 8)

    def test_reverse_toolkit_wrapper_forwards_ilspy_member_token(self):
        with mock.patch("reverse_toolkit.run_reverse_toolkit", return_value='{"success":true}') as run:
            reverse_toolkit_tool(
                action="ilspycmd", path="sample.dll", member="0x0600002A",
            )

        self.assertEqual(run.call_args.kwargs["member"], "0x0600002A")

    def test_ilspy_output_defaults_to_workspace_and_keeps_complete_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workspace = Workspace(str(root))
            sample = root / "sample.dll"
            sample.write_bytes(b"managed fixture")
            with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value='{"success":true}') as run:
                reverse_toolkit_tool(ws=workspace, action="ilspycmd", path=str(sample))

        output_dir = Path(run.call_args.kwargs["output_dir"])
        self.assertTrue(output_dir.is_relative_to(root))
        self.assertIn("managed", output_dir.parts)

    def test_dnlib_manifest_defaults_to_workspace_output(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"managed fixture")
            with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value='{"success":true}') as run:
                reverse_toolkit_tool(ws=Workspace(str(root)), action="dnlib_asmresolver", path=str(sample))

        output_dir = Path(run.call_args.kwargs["output_dir"])
        self.assertTrue(output_dir.is_relative_to(root))
        self.assertTrue(output_dir.name.startswith("dnlib_asmresolver-"))

    def test_ghidra_decompile_defaults_to_workspace_output_for_paged_readback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            expected_name = f"sample-{__import__('hashlib').sha256(sample.read_bytes()).hexdigest()[:16]}"
            workspace = Workspace(str(root))
            with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value='{"success":true}') as run:
                reverse_toolkit_tool(ws=workspace, action="ghidra_decompile", path=str(sample))

        project_dir = Path(run.call_args.kwargs["project_dir"])
        self.assertTrue(project_dir.is_relative_to(root))
        self.assertEqual(project_dir.parent, root / "InflictionAnalysis" / "Ghidra")
        self.assertEqual(project_dir.name, expected_name)

    def test_managed_output_directory_is_stable_across_cursor_calls(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"managed fixture")
            workspace = Workspace(str(root))
            with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value='{"success":true}') as run:
                reverse_toolkit_tool(ws=workspace, action="ilspycmd", path=str(sample), offset=0)
                first_dir = run.call_args.kwargs["output_dir"]
                reverse_toolkit_tool(ws=workspace, action="ilspycmd", path=str(sample), offset=1)
                second_dir = run.call_args.kwargs["output_dir"]

        self.assertEqual(first_dir, second_dir)

    def test_ilspy_member_token_is_exposed_in_tool_schema(self):
        tool = next(item["function"] for item in TOOL_SCHEMAS if item["function"]["name"] == "reverse_toolkit")
        member = tool["parameters"]["properties"].get("member")

        self.assertIsNotNone(member)
        self.assertIn("metadata token", member["description"].casefold())

    def test_ilspycmd_rejects_invalid_member_token_before_process_launch(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            with mock.patch.object(reverse_toolkit, "_analysis_tool", return_value="ilspycmd.exe"), \
                    mock.patch.object(reverse_toolkit, "_run") as run:
                payload = json.loads(reverse_toolkit.ilspycmd(
                    str(sample), output_dir=td, member="C:/not-a-token",
                ))

        self.assertFalse(payload["success"])
        self.assertIn("metadata token", payload["error"].casefold())
        run.assert_not_called()

    def test_ilspycmd_decompiles_one_managed_member_to_a_token_named_file(self):
        tool_status = json.loads(reverse_toolkit.status())["tools"]
        if not tool_status["ilspycmd"].get("ilspycmd"):
            self.skipTest("bundled ILSpyCmd is unavailable")
        if not tool_status["dnlib_asmresolver"]["dnlib"].get("available"):
            self.skipTest("bundled dnlib is unavailable")
        dotnet = reverse_toolkit._which("dotnet", "dotnet.exe")
        if not dotnet:
            self.skipTest(".NET runtime is unavailable for the fixture assembly")
        runtimes = subprocess.run(
            [dotnet, "--list-runtimes"], capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        runtime_root, version = next(
            (Path(line.split(" [", 1)[1].rstrip("]")), line.split()[1])
            for line in runtimes if line.startswith("Microsoft.NETCore.App ")
        )
        target = runtime_root / version / "System.Console.dll"
        with tempfile.TemporaryDirectory() as td:
            inventory = json.loads(reverse_toolkit.dnlib_asmresolver(
                str(target), output_dir=str(Path(td) / "inventory"), limit=1000,
            ))
            method = next(row for row in inventory["methods"] if row["has_body"])
            payload = json.loads(reverse_toolkit.ilspycmd(
                str(target), output_dir=str(Path(td) / "decompile"),
                member=method["metadata_token"],
            ))
            output_path = Path(payload["member_file"])
            source = output_path.read_text(encoding="utf-8") if output_path.is_file() else ""

        self.assertTrue(payload["success"], payload)
        self.assertEqual(payload["member_token"], method["metadata_token"])
        self.assertTrue(output_path.is_relative_to(Path(td)))
        self.assertGreater(payload["member_size_bytes"], 0)
        self.assertIn(method["name"], source)

    def test_ilspycmd_reports_and_pages_all_generated_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"managed fixture")

            def fake_run(command, timeout=300, cwd=None):
                out = Path(command[3])
                out.mkdir(parents=True, exist_ok=True)
                for index in range(230):
                    (out / f"Type{index:03}.cs").write_text(f"class Type{index} {{}}", encoding="utf-8")
                return {"ok": True, "returncode": 0, "output": "done", "cmd": command}

            with mock.patch.object(reverse_toolkit, "_analysis_tool", return_value="ilspycmd.exe"), \
                    mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run):
                payload = json.loads(reverse_toolkit.ilspycmd(
                    str(sample), output_dir=str(root / "out"), offset=200, limit=50,
                ))
            manifest_payload = json.loads(Path(payload["files_manifest"]).read_text(encoding="utf-8"))

        self.assertTrue(payload["success"])
        self.assertEqual(payload["files_total"], 230)
        self.assertEqual(len(payload["files"]), 30)
        self.assertEqual(payload["files_offset"], 200)
        self.assertEqual(payload["files_next_offset"], 230)
        self.assertFalse(payload["files_more"])
        self.assertEqual(manifest_payload["files_total"], 230)

    def test_managed_method_page_is_compacted_without_losing_cursor(self):
        methods = [{
            "type": f"Namespace.Type{index}", "name": f"Method{index}",
            "signature": f"void Namespace.Type{index}::Method(string value{index})",
            "metadata_token": f"0x0600{index:04X}", "rva": index * 16,
            "has_body": True, "instruction_count": 12,
        } for index in range(200)]
        response = {
            "success": True, "action": "dnlib_asmresolver",
            "methods": methods, "methods_total": 200,
            "methods_offset": 0, "methods_next_offset": 200,
            "methods_more": False, "methods_manifest": "workspace/managed-methods.json",
        }
        with tempfile.TemporaryDirectory() as td, mock.patch.object(
            reverse_toolkit, "run_reverse_toolkit", return_value=json.dumps(response),
        ):
            result = reverse_toolkit_tool(ws=Workspace(td), action="dnlib_asmresolver")

        decoded = json.loads(result)
        self.assertLessEqual(len(result), 9000)
        self.assertGreater(len(decoded["methods"]), 0)
        self.assertLess(len(decoded["methods"]), 200)
        self.assertEqual(decoded["methods_next_offset"], len(decoded["methods"]))
        self.assertTrue(decoded["methods_more"])

    def test_ghidra_decompile_passes_limit_offset(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.bin"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            fake_headless = Path(td) / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")
            out_json = {
                "functions": [], "count": 0, "matched": 0, "offset": 5,
                "limit": 7, "decompilation_mode": "serial",
                "estimated_body_bytes": 25000, "decompilable_functions": 6,
            }

            def fake_run(cmd, timeout=300, cwd=None):
                self.assertEqual(cmd[3:5], ["-max-cpu", str(reverse_toolkit._ghidra_max_cpu())])
                proj = Path(cmd[1])
                (proj / "decompiled").mkdir(parents=True, exist_ok=True)
                _write_ghidra_journal(proj, out_json)
                script = proj / "InflictionDecompile.java"
                self.assertTrue(script.exists())
                text = script.read_text(encoding="utf-8")
                self.assertIn("int limit = 7;", text)
                self.assertIn("int offset = 5;", text)
                self.assertIn("getGlobalSymbols(targetName)", text)
                self.assertIn("createFunction(address, symbol.getName())", text)
                self.assertIn("import ghidra.program.model.mem.MemoryBlock;", text)
                self.assertNotIn("import ghidra.program.model.listing.MemoryBlock;", text)
                self.assertIn("getFunctionContaining(address)", text)
                self.assertIn("setName(targetName, SourceType.USER_DEFINED)", text)
                self.assertNotIn("fn.isThunk() && (target.length() == 0 || !name.toLowerCase().contains(target))", text)
                self.assertIn("fn.isExternal()", text)
                self.assertIn("fn.getThunkedFunction(true)", text)
                self.assertIn("is_thunk", text)
                self.assertIn("thunk_target", text)
                self.assertIn("ParallelDecompiler.createChunkingParallelDecompiler", text)
                self.assertIn("parallel.decompileFunctions(batch)", text)
                self.assertIn("decompilableFunctions >= 8 && estimatedBodyBytes >= 100000L", text)
                self.assertIn("decompiler.decompileFunction(fn, 60, monitor)", text)
                self.assertIn("return jsonRecord(fn, status, error, body);", text)
                self.assertIn("decompilation_mode", text)
                self.assertIn("for (int index = batchStart; index <= batchEnd; index++)", text)
                self.assertIn("if (line == null)", text)
                self.assertIn("long targetRva = -1L;", text)
                return {"ok": True, "returncode": 0, "output": "ok", "cmd": cmd}

            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)):
                with mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run):
                    payload = json.loads(reverse_toolkit.ghidra_decompile(str(sample), limit=7, offset=5))

        self.assertTrue(payload["success"])
        self.assertEqual(payload["action"], "ghidra_decompile")
        self.assertEqual(payload["decompile"]["limit"], 7)
        self.assertEqual(payload["decompile"]["offset"], 5)
        self.assertEqual(payload["decompile"]["decompilation_mode"], "serial")
        self.assertEqual(payload["decompile"]["estimated_body_bytes"], 25000)
        self.assertEqual(payload["decompile"]["decompilable_functions"], 6)
        saved = json.loads(Path(payload["output_file"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["pages"][0]["decompilation_mode"], "serial")
        self.assertEqual(saved["pages"][0]["estimated_body_bytes"], 25000)

    def test_ghidra_cpu_limit_is_bounded_and_configurable(self):
        with mock.patch.object(reverse_toolkit.os, "cpu_count", return_value=16):
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(reverse_toolkit._ghidra_max_cpu(), 8)
            with mock.patch.dict(os.environ, {"INFLICTION_GHIDRA_MAX_CPU": "4"}, clear=True):
                self.assertEqual(reverse_toolkit._ghidra_max_cpu(), 4)
            with mock.patch.dict(os.environ, {"INFLICTION_GHIDRA_MAX_CPU": "64"}, clear=True):
                self.assertEqual(reverse_toolkit._ghidra_max_cpu(), 16)
            with mock.patch.dict(os.environ, {"INFLICTION_GHIDRA_MAX_CPU": "invalid"}, clear=True):
                self.assertEqual(reverse_toolkit._ghidra_max_cpu(), 8)

    def test_ghidra_default_sweep_covers_more_than_the_old_200_function_page(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            with mock.patch.object(reverse_toolkit, "ghidra_decompile", return_value="{}") as decompile:
                reverse_toolkit.run_reverse_toolkit("ghidra_decompile", path=str(sample))

        self.assertEqual(decompile.call_args.kwargs["limit"], 5000)
        self.assertEqual(decompile.call_args.kwargs["timeout"], 1800)

    def test_ghidra_project_path_is_relocated_out_of_hidden_workspace_directories(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            requested_project = root / ".infliction" / "reverse-analysis" / "ghidra-sample"
            fake_headless = root / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")
            out_json = {"functions": [], "count": 0, "matched": 0,
                        "total_functions": 0, "offset": 0, "limit": 20}

            def fake_run(cmd, timeout=300, cwd=None):
                project_path = Path(cmd[1])
                _write_ghidra_journal(project_path, out_json)
                return {"ok": True, "returncode": 0, "output": "ok", "cmd": cmd}

            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)), \
                    mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run) as run:
                payload = json.loads(reverse_toolkit.ghidra_decompile(
                    str(sample), project_dir=str(requested_project), limit=20,
                ))

        actual_project = Path(payload["project_dir"])
        self.assertTrue(payload["success"])
        self.assertTrue(actual_project.is_relative_to(root))
        self.assertFalse(any(part.startswith(".") for part in actual_project.parts[1:]))
        self.assertNotEqual(str(actual_project), str(requested_project))
        self.assertEqual(Path(run.call_args.args[0][1]), actual_project)

    def test_tool_wrapper_dispatches(self):
        with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value='{"success": true, "action": "status"}') as run:
            out = reverse_toolkit_tool(action="status")
        self.assertIn('"success": true', out.lower())
        run.assert_called_once()

    def test_ghidra_read_recovers_last_workspace_session_after_wrong_project_path(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Workspace(td)
            expected = str(Path(td) / ".infliction-ghidra-session")
            replies = [
                json.dumps({"success": True, "action": "ghidra_decompile",
                            "project_dir": expected}),
                json.dumps({"success": False, "action": "ghidra_read",
                            "error": "Ghidra-Decompilergebnis nicht gefunden."}),
                json.dumps({"success": True, "action": "ghidra_read",
                            "project_dir": expected, "name": "FUN_1"}),
            ]
            with mock.patch.object(
                reverse_toolkit, "run_reverse_toolkit", side_effect=replies,
            ) as invoke:
                reverse_toolkit_tool(
                    ws=workspace, action="ghidra_decompile", path="sample.dll",
                )
                out = reverse_toolkit_tool(
                    ws=workspace, action="ghidra_read", project_dir="wrong/path",
                    function="FUN_1",
                )

        self.assertIn('"success": true', out.lower())
        self.assertEqual(invoke.call_count, 3)
        self.assertEqual(invoke.call_args.kwargs["project_dir"], expected)

    def test_ghidra_read_normalizes_project_directory_passed_as_path(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Workspace(td)
            project = Path(td) / "ghidra-project"
            (project / "decompiled").mkdir(parents=True)
            (project / "decompiled" / "decompile.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(
                reverse_toolkit, "run_reverse_toolkit",
                return_value=json.dumps({"success": True, "action": "ghidra_read"}),
            ) as invoke:
                reverse_toolkit_tool(
                    ws=workspace, action="ghidra_read", path=str(project),
                    function="FUN_1",
                )

        self.assertEqual(invoke.call_args.kwargs["project_dir"], str(project))
        self.assertIsNone(invoke.call_args.kwargs["path"])

    def test_large_ghidra_manifest_is_compacted_and_kept_valid_json(self):
        manifest = [{
            "name": f"FUN_{index:08X}", "entry": f"0x{index:X}",
            "sig": f"void FUN_{index:08X}(void)", "decompiled_chars": 120,
        } for index in range(500)]
        payload = {
            "success": True, "action": "ghidra_decompile",
            "project_dir": "C:/temporary/ghidra", "output_file": "decompile.json",
            "decompile": {"matched": 500, "limit": 5000, "offset": 0,
                          "functions": manifest},
        }
        with tempfile.TemporaryDirectory() as td, mock.patch.object(
            reverse_toolkit, "run_reverse_toolkit",
            return_value=json.dumps(payload),
        ):
            result = reverse_toolkit_tool(ws=Workspace(td), action="ghidra_decompile")

        decoded = json.loads(result)
        decompile = decoded["decompile"]
        self.assertLessEqual(len(result), 9000)
        self.assertEqual(decompile["manifest_total"], 500)
        self.assertTrue(decompile["manifest_more"])
        self.assertEqual(decompile["manifest_next_offset"], len(decompile["functions"]))
        self.assertGreater(len(decompile["functions"]), 0)

    def test_tool_resolves_relative_binary_from_workspace_and_surfaces_json_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "Wldp.dll"
            target.write_bytes(b"MZ")
            with mock.patch.object(
                reverse_toolkit, "run_reverse_toolkit",
                return_value='{"success": false, "action": "ghidra_headless", "error": "missing"}',
            ) as invoke:
                ok, output = run_tool(
                    Workspace(str(root)), "reverse_toolkit",
                    {"action": "ghidra_headless", "path": "Wldp.dll"},
                )

        self.assertFalse(ok)
        self.assertIn('"success": false', output)
        self.assertEqual(invoke.call_args.kwargs["path"], str(target))

    def test_report_aggregates_actions(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.bin"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", side_effect=[
                json.dumps({"success": True, "action": "detect_it_easy"}),
                json.dumps({"success": False, "action": "floss_capa", "error": "missing"}),
            ]) as run:
                payload = json.loads(reverse_toolkit.analysis_report(str(sample), actions=["detect_it_easy", "floss_capa"]))
        self.assertTrue(payload["success"])
        self.assertEqual(payload["action"], "report")
        self.assertEqual(payload["summary"]["successful"], 1)
        self.assertEqual(payload["summary"]["failed"], 1)
        self.assertFalse(payload["complete"])
        self.assertEqual(payload["failed_actions"], ["floss_capa"])
        self.assertEqual(run.call_count, 2)

    def test_report_marks_source_changed_during_analysis_incomplete(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "source.bin"
            sample.write_bytes(b"initial bytes")
            original_hash = reverse_toolkit._sha256_file(sample)
            workflow = {
                "success": True, "sha256": original_hash,
                "file_type": "unknown", "unavailable_tools": [],
            }

            def mutate_target(*_args, **_kwargs):
                sample.write_bytes(b"changed bytes")
                return json.dumps({"success": True, "action": "strings"})

            with mock.patch.object(reverse_toolkit, "select_workflow", return_value=json.dumps(workflow)):
                with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", side_effect=mutate_target):
                    payload = json.loads(reverse_toolkit.analysis_report(
                        str(sample), actions=["strings"],
                    ))

        self.assertFalse(payload["complete"])
        self.assertFalse(payload["target_integrity"]["unchanged"])
        self.assertEqual(payload["target_integrity"]["sha256_before"], original_hash)
        self.assertNotEqual(
            payload["target_integrity"]["sha256_after"],
            payload["target_integrity"]["sha256_before"],
        )
        self.assertIn("changed during report", " ".join(payload["caveats"]))

    def test_report_rejects_evidence_from_a_different_file_hash(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "source.bin"
            sample.write_bytes(b"report target")
            expected_hash = reverse_toolkit._sha256_file(sample)
            workflow = {
                "success": True, "sha256": expected_hash,
                "file_type": "unknown", "unavailable_tools": [],
            }
            result = {
                "success": True, "action": "strings",
                "target_sha256": "0" * 64,
            }
            with mock.patch.object(reverse_toolkit, "select_workflow", return_value=json.dumps(workflow)):
                with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value=json.dumps(result)):
                    payload = json.loads(reverse_toolkit.analysis_report(
                        str(sample), actions=["strings"],
                    ))

        self.assertFalse(payload["complete"])
        self.assertEqual(payload["source_mismatch_actions"], ["strings"])

    def test_report_can_write_a_source_bound_markdown_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "source.bin"
            sample.write_bytes(b"report target; OBSERVEDMARKER")
            target_hash = reverse_toolkit._sha256_file(sample)
            output = root / "analysis.md"
            payload = json.loads(reverse_toolkit_tool(
                ws=Workspace(td), action="report", path="source.bin",
                output="analysis.md", actions=["strings"],
            ))

            report_text = output.read_text(encoding="utf-8")

        self.assertTrue(payload["success"])
        self.assertEqual(payload["report_file"], str(output.resolve()))
        self.assertIn(target_hash, report_text)
        self.assertIn("OBSERVEDMARKER", report_text)
        self.assertIn("string_scan", report_text)
        self.assertIn("Caveats", report_text)

    def test_report_indexes_structured_evidence_with_json_pointer_and_binary_locator(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            result = {
                "success": True,
                "action": "ghidra_decompile",
                "target_sha256": reverse_toolkit._sha256_file(sample),
                "evidence": [{
                    "kind": "decompiler_function",
                    "function": "FUN_180001000",
                    "rva": "0x1000",
                    "excerpt": "return 1;",
                }],
            }
            report_path = root / "analysis.md"
            with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value=json.dumps(result)):
                payload = json.loads(reverse_toolkit.analysis_report(
                    str(sample), actions=["ghidra_decompile"], output=str(report_path),
                ))
            markdown = report_path.read_text(encoding="utf-8")

        self.assertEqual(payload["evidence_index"]["total"], 1)
        entry = payload["evidence_index"]["items"][0]
        self.assertEqual(entry["json_pointer"], "/results/ghidra_decompile/evidence/0")
        self.assertEqual(entry["locator"], {"function": "FUN_180001000", "rva": "0x1000"})
        self.assertEqual(entry["target_sha256"], result["target_sha256"])
        self.assertIn("/results/ghidra_decompile/evidence/0", markdown)

    def test_report_never_marks_fallback_strings_as_complete_family_analysis(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "report.pdf"
            sample.write_bytes(b"%PDF-1.7\nhello")
            with mock.patch.object(reverse_toolkit, "status", return_value=json.dumps({"tools": {}})):
                with mock.patch.object(reverse_toolkit, "_which", return_value=None):
                    payload = json.loads(reverse_toolkit.analysis_report(str(sample)))

        self.assertEqual(payload["selected"], ["strings"])
        self.assertFalse(payload["complete"])
        self.assertEqual(payload["coverage_status"], "partial")
        self.assertIn("tika_extract", payload["capability_gaps"])

    def test_report_does_not_mark_a_partial_ghidra_page_complete(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            workflow = {
                "success": True,
                "baseline_steps": [],
                "recommended_steps": [{"tool": "ghidra_decompile", "available": True}],
                "fallback_steps": [],
                "unavailable_tools": [],
            }
            partial_page = {
                "success": True, "action": "ghidra_decompile",
                "decompile": {
                    "total_functions": 300, "offset": 0, "limit": 200,
                    "next_offset": 200, "has_more": True,
                    "failed_count": 0, "empty_count": 0,
                },
            }
            with mock.patch.object(reverse_toolkit, "select_workflow", return_value=json.dumps(workflow)):
                with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value=json.dumps(partial_page)):
                    payload = json.loads(reverse_toolkit.analysis_report(str(sample)))

        self.assertFalse(payload["complete"])
        self.assertEqual(payload["coverage_status"], "partial")
        self.assertEqual(payload["partial_actions"], ["ghidra_decompile"])

    def test_report_default_actions_follow_detected_format_capabilities(self):
        with tempfile.TemporaryDirectory() as td:
            native = Path(td) / "sample.elf"
            native.write_bytes(b"\x7fELF" + b"\x02\x01\x01" + b"\x00" * 64)
            workflow = {
                "success": True, "baseline_steps": [
                    {"tool": "lief_pefile", "available": True},
                ], "recommended_steps": [
                    {"tool": "ghidra_decompile", "available": True},
                    {"tool": "floss_capa", "available": False},
                ], "fallback_steps": [],
            }
            with mock.patch.object(reverse_toolkit, "select_workflow", return_value=json.dumps(workflow)):
                with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value='{"success":true}') as run:
                    payload = json.loads(reverse_toolkit.analysis_report(str(native)))

        self.assertEqual(payload["selected"], ["lief_pefile", "ghidra_decompile"])
        self.assertEqual([call.args[0] for call in run.call_args_list], ["lief_pefile", "ghidra_decompile"])

    def test_report_default_does_not_send_zip_to_binary_decompilers(self):
        with tempfile.TemporaryDirectory() as td:
            archive_path = Path(td) / "sample.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("notes.txt", "hello")
            with mock.patch.object(reverse_toolkit, "run_reverse_toolkit", return_value='{"success":true}') as run:
                payload = json.loads(reverse_toolkit.analysis_report(str(archive_path)))

        self.assertEqual(payload["selected"], ["archive_inventory"])
        run.assert_called_once_with("archive_inventory", path=str(archive_path), timeout=300)

    def test_report_counts_failed_ghidra_invocation_as_failed(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.bin"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            project = Path(td) / "ghidra-project"
            fake_headless = Path(td) / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")
            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)):
                with mock.patch.object(reverse_toolkit, "_run", return_value={
                    "ok": False, "returncode": 1, "output": "headless failed",
                    "cmd": [str(fake_headless)],
                }):
                    with mock.patch("tempfile.mkdtemp", return_value=str(project)):
                        payload = json.loads(reverse_toolkit.analysis_report(
                            str(sample), actions=["ghidra_decompile"],
                        ))

        result = payload["results"]["ghidra_decompile"]
        self.assertFalse(result["success"])
        self.assertEqual(payload["summary"]["successful"], 0)
        self.assertEqual(payload["summary"]["failed"], 1)

    def test_ghidra_decompile_marks_reconstructed_output(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.bin"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            fake_headless = Path(td) / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")
            out_json = {"functions": [{"name": "f", "decompiled": "int f(){return 1;}"}], "count": 1, "matched": 1, "offset": 0, "limit": 200}

            def fake_run(cmd, timeout=300, cwd=None):
                proj = Path(cmd[1])
                (proj / "decompiled").mkdir(parents=True, exist_ok=True)
                _write_ghidra_journal(proj, out_json)
                return {"ok": True, "returncode": 0, "output": "ok", "cmd": cmd}

            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)):
                with mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run):
                    payload = json.loads(reverse_toolkit.ghidra_decompile(str(sample)))

        self.assertEqual(payload.get("classification"), "reconstructed")
        self.assertIn("confidence", payload)
        self.assertTrue(payload.get("caveats"))

    def test_ghidra_decompile_returns_a_compact_function_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.bin"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            fake_headless = Path(td) / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")
            full_code = "int recovered_function() { return 7; }"

            def fake_run(cmd, timeout=300, cwd=None):
                proj = Path(cmd[1])
                (proj / "decompiled").mkdir(parents=True, exist_ok=True)
                _write_ghidra_journal(proj, {
                    "functions": [{
                        "name": "recovered_function", "entry": "0x1000",
                        "sig": "int recovered_function(void)", "decompiled": full_code,
                    }], "count": 1, "matched": 1, "offset": 0, "limit": 200,
                })
                return {"ok": True, "returncode": 0, "output": "ok", "cmd": cmd}

            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)):
                with mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run):
                    payload = json.loads(reverse_toolkit.ghidra_decompile(str(sample)))

        self.assertEqual(payload["decompile"]["functions"][0]["name"], "recovered_function")
        self.assertEqual(payload["decompile"]["functions"][0]["decompiled_chars"], len(full_code))
        self.assertNotIn(full_code, json.dumps(payload))

    def test_ghidra_decompile_reports_page_and_per_function_coverage(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            fake_headless = Path(td) / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")

            def fake_run(cmd, timeout=300, cwd=None):
                project = Path(cmd[1])
                script = (project / "InflictionDecompile.java").read_text(encoding="utf-8")
                self.assertIn("decompile_status", script)
                self.assertIn("total_functions", script)
                (project / "decompiled").mkdir(parents=True, exist_ok=True)
                _write_ghidra_journal(project, {
                    "functions": [
                        {"name": "good", "decompiled": "int good(){return 1;}",
                         "decompile_status": "decompiled"},
                        {"name": "bad", "decompiled": "", "decompile_status": "failed",
                         "decompile_error": "timeout"},
                    ],
                    "total_functions": 5,
                    "offset": 2,
                    "limit": 2,
                    "next_offset": 4,
                    "has_more": True,
                    "attempted_count": 2,
                    "success_count": 1,
                    "failed_count": 1,
                    "empty_count": 0,
                })
                return {"ok": True, "returncode": 0, "output": "ok", "cmd": cmd}

            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)):
                with mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run):
                    payload = json.loads(reverse_toolkit.ghidra_decompile(
                        str(sample), offset=2, limit=2,
                    ))

        report = payload["decompile"]
        self.assertEqual(report["total_functions"], 5)
        self.assertEqual(report["next_offset"], 4)
        self.assertTrue(report["has_more"])
        self.assertEqual((report["success_count"], report["failed_count"]), (1, 1))
        self.assertEqual(report["functions"][1]["decompile_status"], "failed")
        self.assertEqual(report["functions"][1]["decompile_error"], "timeout")

    def test_ghidra_external_functions_are_accounted_without_false_decompile_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            fake_headless = root / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")

            def fake_run(cmd, timeout=300, cwd=None):
                project = Path(cmd[1])
                (project / "decompiled").mkdir(parents=True, exist_ok=True)
                _write_ghidra_journal(project, {
                    "total_functions": 2,
                    "functions": [
                        {"name": "internal", "entry": "0x1000",
                         "decompiled": "int internal(){return 1;}",
                         "decompile_status": "decompiled"},
                        {"name": "imported", "entry": "EXTERNAL:KERNEL32.dll::ReadFile",
                         "decompiled": "", "decompile_status": "external",
                         "decompile_error": "External function; implementation is outside the target binary."},
                    ],
                })
                return {"ok": True, "returncode": 0, "output": "ok", "cmd": cmd}

            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)):
                with mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run):
                    payload = json.loads(reverse_toolkit.ghidra_decompile(
                        str(sample), project_dir=str(root / "project"),
                    ))

        self.assertTrue(payload["coverage_complete"])
        self.assertEqual(payload["decompile"]["success_count"], 1)
        self.assertEqual(payload["decompile"]["external_count"], 1)
        self.assertEqual(payload["decompile"]["failed_count"], 0)

    def test_ghidra_timeout_keeps_checkpoint_and_next_page_completes_inventory(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            project = root / "ghidra-project"
            fake_headless = root / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")
            outcomes = iter([
                ({"functions": [{"name": "one", "entry": "0x1000",
                                  "decompiled": "int one(){return 1;}",
                                  "decompile_status": "decompiled"}],
                  "total_functions": 2, "offset": 0, "limit": 2},
                 {"ok": False, "timed_out": True, "error": "Timeout nach 1s"}),
                ({"functions": [{"name": "two", "entry": "0x2000",
                                  "decompiled": "int two(){return 2;}",
                                  "decompile_status": "decompiled"}],
                  "total_functions": 2, "offset": 1, "limit": 1},
                 {"ok": True, "returncode": 0}),
            ])

            def fake_run(cmd, timeout=300, cwd=None):
                payload, result = next(outcomes)
                _write_ghidra_journal(Path(cmd[1]), payload)
                return {**result, "output": "simulated", "cmd": cmd}

            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)):
                with mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run):
                    first = json.loads(reverse_toolkit.ghidra_decompile(
                        str(sample), project_dir=str(project), timeout=1, limit=2,
                    ))
                    second = json.loads(reverse_toolkit.ghidra_decompile(
                        str(sample), project_dir=str(project), timeout=1, limit=1,
                        offset=first["decompile"]["next_offset"],
                    ))

            saved = json.loads((project / "decompiled" / "decompile.json").read_text(encoding="utf-8"))

        self.assertTrue(first["success"])
        self.assertTrue(first["partial_data_saved"])
        self.assertEqual(first["decompile"]["next_offset"], 1)
        self.assertFalse(first["coverage_complete"])
        self.assertEqual(second["decompile"]["offset"], 1)
        self.assertTrue(second["coverage_complete"])
        self.assertEqual([item["name"] for item in saved["functions"]], ["one", "two"])

    def test_ghidra_continuation_processes_existing_project_without_reimport(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            project = root / "ghidra-project"
            fake_headless = root / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")
            commands = []
            offset_rows = {
                0: [{"name": "one", "entry": "0x1000", "decompiled": "int one(){return 1;}",
                     "decompile_status": "decompiled"}],
                1: [{"name": "two", "entry": "0x2000", "decompiled": "int two(){return 2;}",
                     "decompile_status": "decompiled"}],
            }

            def fake_run(cmd, timeout=300, cwd=None):
                commands.append(cmd)
                project_name = cmd[2]
                script = (project / "InflictionDecompile.java").read_text(encoding="utf-8")
                offset = int(re.search(r"int offset = (\d+);", script).group(1))
                _write_ghidra_journal(project, {
                    "functions": offset_rows[offset], "total_functions": 2,
                    "offset": offset, "limit": 1,
                })
                (project / f"{project_name}.gpr").touch()
                return {"ok": True, "returncode": 0, "output": "ok", "cmd": cmd}

            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)):
                with mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run):
                    first = json.loads(reverse_toolkit.ghidra_decompile(
                        str(sample), project_dir=str(project), limit=1, offset=0,
                    ))
                    second = json.loads(reverse_toolkit.ghidra_decompile(
                        str(sample), project_dir=str(project), limit=1,
                        offset=first["decompile"]["next_offset"],
                    ))

        self.assertIn("-import", commands[0])
        self.assertNotIn("-overwrite", commands[0])
        self.assertIn("-process", commands[1])
        self.assertIn("-noanalysis", commands[1])
        self.assertEqual(commands[0][2], commands[1][2])
        self.assertTrue(second["coverage_complete"])

    def test_targeted_ghidra_pass_preserves_full_inventory_coverage(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "sample.dll"
            sample.write_bytes(b"MZ" + b"\x00" * 128)
            project = root / "ghidra-project"
            fake_headless = root / "analyzeHeadless.bat"
            fake_headless.write_text("@echo off\r\n", encoding="utf-8")
            pages = iter([
                {"functions": [
                    {"name": "one", "entry": "0x1000", "decompiled": "int one(){return 1;}", "decompile_status": "decompiled"},
                    {"name": "two", "entry": "0x2000", "decompiled": "int two(){return 2;}", "decompile_status": "decompiled"},
                    {"name": "three", "entry": "0x3000", "decompiled": "int three(){return 3;}", "decompile_status": "decompiled"},
                ], "total_functions": 3, "offset": 0, "limit": 3},
                {"functions": [
                    {"name": "two", "entry": "0x2000", "decompiled": "int two(){return 2;}", "decompile_status": "decompiled"},
                ], "total_functions": 1, "offset": 0, "limit": 1},
            ])

            def fake_run(cmd, timeout=300, cwd=None):
                payload = next(pages)
                project_dir = Path(cmd[1])
                _write_ghidra_journal(project_dir, payload)
                (project_dir / f"{cmd[2]}.gpr").touch()
                return {"ok": True, "returncode": 0, "output": "ok", "cmd": cmd}

            with mock.patch.object(reverse_toolkit, "_find_ghidra_headless", return_value=str(fake_headless)):
                with mock.patch.object(reverse_toolkit, "_run", side_effect=fake_run):
                    first = json.loads(reverse_toolkit.ghidra_decompile(
                        str(sample), project_dir=str(project), limit=3,
                    ))
                    legacy_artifact = Path(first["output_file"])
                    legacy = json.loads(legacy_artifact.read_text(encoding="utf-8"))
                    legacy.pop("inventory_scope", None)
                    legacy["total_functions"] = 1
                    legacy["coverage_complete"] = False
                    legacy_artifact.write_text(json.dumps(legacy), encoding="utf-8")
                    second = json.loads(reverse_toolkit.ghidra_decompile(
                        str(sample), project_dir=str(project), function="two", limit=1,
                    ))

        self.assertTrue(first["coverage_complete"])
        self.assertEqual(second["decompile"]["total_functions"], 3)
        self.assertEqual(second["decompile"]["covered_functions"], 3)
        self.assertEqual(second["decompile"]["count"], 1)
        self.assertTrue(second["coverage_complete"])

    def test_ghidra_read_returns_bounded_function_chunks(self):
        with tempfile.TemporaryDirectory() as td:
            project = Path(td)
            artifact = project / "decompiled" / "decompile.json"
            artifact.parent.mkdir()
            code = "0123456789" * 1000
            artifact.write_text(json.dumps({"functions": [{
                "name": "FUN_1000", "entry": "0x1000", "sig": "void FUN_1000(void)",
                "is_thunk": True, "thunk_target": "TargetFunction", "decompiled": code,
                "decompile_status": "decompiled",
            }], "matched": 1, "total_functions": 10, "coverage_complete": False}), encoding="utf-8")

            first = json.loads(reverse_toolkit.ghidra_read(str(project), function="FUN_1000", char_offset=0, char_limit=6000))
            second = json.loads(reverse_toolkit.ghidra_read(str(project), function="FUN_1000", char_offset=6000, char_limit=6000))

        self.assertTrue(first["success"], first)
        self.assertTrue(first["is_thunk"])
        self.assertEqual(first["thunk_target"], "TargetFunction")
        self.assertEqual(first["decompiled"], code[:6000])
        self.assertEqual(first["next_char_offset"], 6000)
        self.assertEqual(second["decompiled"], code[6000:])
        self.assertFalse(second["more"])
        self.assertEqual(first["decompile_status"], "decompiled")
        self.assertFalse(first["coverage_complete"])
        self.assertEqual(first["inventory_total"], 10)
        self.assertEqual(first["loaded_functions"], 1)
        self.assertLessEqual(len(json.dumps(first)), 9000)

    def test_ghidra_read_reports_unloaded_inventory_rows_separately(self):
        with tempfile.TemporaryDirectory() as td:
            project = Path(td)
            artifact = project / "decompiled" / "decompile.json"
            artifact.parent.mkdir()
            artifact.write_text(json.dumps({
                "functions": [{"name": f"FUN_{i}", "entry": hex(i),
                               "decompiled": "int f(){return 1;}",
                               "decompile_status": "decompiled"} for i in range(3)],
                "total_functions": 9,
                "coverage_complete": False,
            }), encoding="utf-8")

            result = json.loads(reverse_toolkit.ghidra_read(str(project), offset=0, limit=2))

        self.assertEqual(result["inventory_total"], 9)
        self.assertEqual(result["loaded_functions"], 3)
        self.assertEqual(result["uncovered_functions"], 6)
        self.assertFalse(result["coverage_complete"])


if __name__ == "__main__":
    unittest.main()
